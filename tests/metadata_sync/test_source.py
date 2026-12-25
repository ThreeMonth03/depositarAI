"""Metadata transport and pagination contracts with synthetic responses."""

import contextlib
import hashlib
import itertools
import json
import socket
import ssl
import threading
import time
import unittest
from dataclasses import replace
from email.message import Message
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from ssl import SSLCertVerificationError
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from depositarai.catalog import spatial
from depositarai.operations.metadata_sync import source, sync
from depositarai.site import BUILT_IN
from tests.metadata_sync.fixtures import keyset_page


def dataset(number=1, **changes):
    return {
        "id": f"00000000-0000-4000-8000-{number:012d}",
        "name": f"dataset-{number}",
        "title": f"Dataset {number}",
        "private": False,
        "state": "active",
        "type": "dataset",
        "resources": [],
        **changes,
    }


def wire(result=None, *, success=True):
    result = {"count": 1, "results": []} if result is None else result
    return json.dumps({"success": success, "result": result}).encode()


class Response:
    def __init__(
        self,
        body,
        events,
        *,
        status=200,
        headers=None,
        chunk_size=65536,
        read_error=None,
    ):
        self.body, self.events = body, events
        self.status = status
        self.headers = Message()
        for name, value in {
            "Content-Type": "application/json",
            **(headers or {}),
        }.items():
            if value is not None:
                self.headers[name] = value
        self.chunk_size = chunk_size
        self.read_error = read_error
        self.offset = 0
        self.closed = 0

    def __enter__(self):
        self.events.append(("enter",))
        return self

    def __exit__(self, kind, _error, _traceback):
        self.events.append(("exit", kind.__name__ if kind else None))
        self.closed += 1
        return False

    def read1(self, size):
        self.events.append(("read", size))
        if self.read_error is not None:
            raise self.read_error
        end = self.offset + min(size, self.chunk_size)
        part = self.body[self.offset : end]
        self.offset += len(part)
        return part


class LoopbackTransportTests(unittest.TestCase):
    def serve(self, write_response):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                with contextlib.suppress(
                    BrokenPipeError, ConnectionResetError
                ):
                    write_response(self)

            def log_message(self, _format, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return patch.object(
            source, "ENDPOINT", f"http://127.0.0.1:{server.server_port}/"
        )

    @staticmethod
    def send_headers(handler, size):
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(size))
        handler.end_headers()

    def test_header_and_body_share_the_absolute_request_deadline(self):
        now = 100.0
        deadline = now + 0.5
        response = Response(wire(), [], chunk_size=1)
        read = response.read1

        def receive_headers():
            nonlocal now
            now += 0.25
            return response

        def receive_body(size):
            nonlocal now
            now += 0.25
            return read(size)

        connection = Mock()
        connection.getresponse.side_effect = receive_headers
        with (
            patch.object(
                source, "time", SimpleNamespace(monotonic=lambda: now)
            ),
            patch.object(source, "_PageConnection", return_value=connection),
            patch.object(
                source,
                "Thread",
                side_effect=lambda *, target, daemon: SimpleNamespace(
                    start=target
                ),
            ),
            patch.object(response, "read1", side_effect=receive_body) as body,
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            source.fetch_page(None, 1, deadline)
        self.assertEqual("timeout", caught.exception.code)
        body.assert_called_once()
        self.assertEqual(1, response.closed)

    def test_truncated_declared_length_retries_the_download(self):
        requests = []

        def write_response(handler):
            requests.append(handler.path)
            self.send_headers(handler, 100)
            handler.wfile.write(b"{}")

        with (
            self.serve(write_response),
            patch.object(sync.time, "sleep"),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            sync._Download(time.monotonic() + 60, retry=True).acquire(None)
        self.assertEqual("source_connection_failed", caught.exception.code)
        self.assertEqual(3, len(requests))
        self.assertEqual(1, len(set(requests)))

    def test_a_file_has_any_type_but_no_redirect_and_no_endless_answer(self):
        agents = []

        def write_response(handler):
            agents.append(handler.headers["User-Agent"])
            if handler.path == "/moved.pdf":
                handler.send_response(302)
                handler.send_header("Location", "/a.pdf")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            handler.send_response(200)
            handler.send_header("Content-Type", "application/pdf")
            handler.end_headers()
            handler.wfile.write(b"%PDF")
            for _ in range(20 if handler.path == "/slow.pdf" else 0):
                time.sleep(0.05)
                handler.wfile.write(b".")

        def fetch(path, limit=4):
            return source.fetch_file(
                source.ENDPOINT + path, time.monotonic() + 30, limit=limit
            )

        with self.serve(write_response):
            self.assertEqual(b"%PDF", fetch("a.pdf"))
            for path, code, options in (
                ("a.pdf", "source_page_limit", {"limit": 3}),
                ("moved.pdf", "source_http_status", {}),
                ("slow.pdf", "timeout", {"limit": 100}),
            ):
                with (
                    self.subTest(code),
                    patch.object(source, "FILE_TIMEOUT_SECONDS", 0.5),
                    self.assertRaises(source.MetadataSourceError) as caught,
                ):
                    fetch(path, **options)
                self.assertEqual(code, caught.exception.code)
        self.assertEqual({source.USER_AGENT}, set(agents))
        self.assertEqual(4, len(agents))

    def test_expired_dns_can_finish_without_opening_a_socket(self):
        release = threading.Event()
        finished = threading.Event()
        finish = source._PageConnection.finish

        def resolve(*_args, **_kwargs):
            release.wait(2)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("", 80))]

        def close(connection):
            finish(connection)
            finished.set()

        with (
            patch.object(source.socket, "getaddrinfo", side_effect=resolve),
            patch.object(source.socket, "socket") as open_socket,
            patch.object(source._PageConnection, "finish", close),
        ):
            try:
                with self.assertRaises(source.MetadataSourceError) as caught:
                    source.fetch_page(None, 1, time.monotonic() + 0.3)
                self.assertEqual("timeout", caught.exception.code)
                self.assertFalse(finished.is_set())
            finally:
                release.set()
                self.assertTrue(finished.wait(1))
            open_socket.assert_not_called()


class FetchPageTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.deadline = 10

    def response(self, raw=None, **options):
        return Response(wire() if raw is None else raw, self.events, **options)

    def fetch(self, response, *, ticks=None, parser=None, after_id=None):
        self.events.clear()
        ticks = itertools.repeat(0.0) if ticks is None else iter(ticks)
        parse = source.strict_json if parser is None else parser

        def clock():
            value = next(ticks)
            self.events.append(("clock", value))
            return value

        def read_page(request, deadline):
            self.events.append(("open", deadline))
            return source._request_body(connection, request, deadline)

        def parse_response(raw):
            self.events.append(("parse", raw))
            return parse(raw)

        connection = Mock()
        connection.getresponse.return_value = response
        self.connection = connection
        with (
            patch.object(source, "_read_page", side_effect=read_page) as read,
            patch.object(source.time, "monotonic", side_effect=clock) as timer,
            patch.object(source, "strict_json", side_effect=parse_response),
        ):
            self.read, self.timer = read, timer
            return source.fetch_page(after_id, 3, self.deadline)

    def event_names(self):
        return [event[0] for event in self.events]

    def read_sizes(self):
        return [event[1] for event in self.events if event[0] == "read"]

    def test_request_is_anonymous_and_uses_the_fixed_ckan_endpoint(self):
        self.fetch(self.response(), after_id=dataset()["id"])
        request = self.read.call_args.args[0]
        url = urlsplit(request.full_url)
        self.assertEqual("https", url.scheme)
        self.assertEqual("data.depositar.io", url.hostname)
        self.assertEqual("/api/3/action/package_search", url.path)
        self.assertEqual(
            {
                "include_private": ["false"],
                "sort": ["id asc"],
                "fq": [f"id:{{{dataset()['id']} TO *]"],
                "rows": ["3"],
            },
            parse_qs(url.query),
        )
        self.assertEqual("application/json", request.get_header("Accept"))
        self.assertEqual("identity", request.get_header("Accept-encoding"))
        self.assertEqual(
            "depositar-public-metadata-sync/1",
            request.get_header("User-agent"),
        )
        self.assertIsNone(request.get_header("Authorization"))
        self.assertIsNone(request.get_header("Cookie"))
        self.connection.request.assert_called_once_with(
            "GET",
            request.selector,
            body=None,
            headers=dict(request.header_items()),
        )

    def test_file_request_encodes_unicode_but_keeps_existing_escapes(self):
        url = "https://example.org/水%20溫.csv"
        with patch.object(source, "_read_page") as read:
            source.fetch_file(url, self.deadline, limit=100)
        request = read.call_args.args[0]
        # putrequest encodes the request line without opening a socket.
        HTTPConnection("example.org").putrequest("GET", request.selector)
        self.assertEqual("/%E6%B0%B4%20%E6%BA%AB.csv", request.selector)

    def test_first_request_has_no_range_or_offset(self):
        self.fetch(self.response())
        request = self.read.call_args.args[0]
        self.assertEqual(
            {"include_private": ["false"], "rows": ["3"], "sort": ["id asc"]},
            parse_qs(urlsplit(request.full_url).query),
        )

    def test_request_deadline_uses_initial_remaining_time_and_cap(self):
        for initial, expected in ((4, 10), (-80, -20)):
            with self.subTest(initial=initial):
                self.fetch(self.response(), ticks=[initial] * 4)
                self.assertEqual(expected, self.read.call_args.args[1])
                self.assertEqual(1, self.read.call_count)

    def test_expired_before_open_does_not_build_or_open(self):
        with self.assertRaisesRegex(
            source.MetadataSourceError, "^refresh deadline exceeded$"
        ):
            self.fetch(self.response(), ticks=[10])
        self.read.assert_not_called()
        self.assertEqual(["clock"], self.event_names())

    def test_headers_win_over_length_and_expired_body_deadline(self):
        cases = (
            ({"status": 302}, "source_http_status"),
            ({"status": 403}, "source_http_status"),
            (
                {"headers": {"Content-Type": "text/html"}},
                "source_http_headers",
            ),
            ({"headers": {"Content-Encoding": "gzip"}}, "source_http_headers"),
        )
        for options, code in cases:
            with self.subTest(options=options):
                headers = {"Content-Length": "999999999"}
                headers.update(options.get("headers", {}))
                response = self.response(
                    status=options.get("status", 200), headers=headers
                )
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.fetch(response, ticks=[0, 11])
                self.assertEqual(code, caught.exception.code)
                self.assertEqual([], self.read_sizes())
                self.assertEqual(1, self.timer.call_count)
                self.assertEqual(1, response.closed)
                self.assertNotIn("parse", self.event_names())

    def test_a_refusal_keeps_the_status_of_the_source(self):
        for status, code in (
            (404, "source_http_status"),
            (503, "source_http_5xx"),
        ):
            connection = Mock()
            connection.getresponse.return_value = Response(
                b"", [], status=status
            )
            with (
                self.subTest(status=status),
                self.assertRaises(source.MetadataSourceError) as caught,
            ):
                source._request_body(
                    connection, MagicMock(), time.monotonic() + 5
                )
            error = caught.exception
            self.assertEqual((error.code, error.http_status), (code, status))

    def test_a_later_success_forgets_the_status_of_the_refusal(self):
        refused = source.MetadataSourceError(
            "busy", code="source_http_5xx", http_status=503
        )
        download = sync._Download(time.monotonic() + 60, retry=True)
        with (
            patch.object(
                source, "observed_download", side_effect=[refused, ([], 1, {})]
            ),
            patch.object(sync.time, "sleep"),
        ):
            download.acquire(None)
        fields = download.receipt_fields()
        self.assertEqual(1, fields["retry_count"])
        self.assertNotIn("http_status", fields)

    def test_missing_type_and_non_identity_encoding_are_rejected(self):
        for headers in (
            {"Content-Type": None},
            {"Content-Encoding": ""},
            {"Content-Encoding": "IDENTITY"},
        ):
            with self.subTest(headers=headers):
                response = self.response(headers=headers)
                with self.assertRaisesRegex(
                    source.MetadataSourceError, "response headers"
                ):
                    self.fetch(response)
                self.assertEqual([], self.read_sizes())
                self.assertEqual(1, response.closed)

    def test_content_type_parameters_and_decimal_lengths_are_accepted(self):
        raw = wire()
        arabic = str(len(raw)).translate(
            str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
        )
        for declared in (None, str(len(raw)), arabic):
            with self.subTest(declared=declared):
                response = self.response(
                    raw,
                    headers={
                        "Content-Type": "application/json; charset=utf-8",
                        "Content-Length": declared,
                    },
                )
                self.assertEqual(
                    {"count": 1, "results": []}, self.fetch(response)
                )
                self.assertEqual(1, response.closed)

    def test_invalid_declared_lengths_refuse_before_read(self):
        for declared in ("", "-1", "+1", "1.0", "one", "²", "999999999"):
            with self.subTest(declared=declared):
                response = self.response(headers={"Content-Length": declared})
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.fetch(response)
                self.assertEqual("source_page_limit", caught.exception.code)
                self.assertEqual([], self.read_sizes())
                self.assertEqual(1, response.closed)

    def test_zero_declared_length_reaches_post_close_json_error(self):
        response = self.response(b"", headers={"Content-Length": "0"})
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.fetch(response)
        self.assertEqual("source_json_invalid", caught.exception.code)
        self.assertEqual(1, response.closed)
        self.assertEqual(["exit", "parse"], self.event_names()[-2:])

    def test_short_chunks_keep_read_sizes_and_parse_after_close(self):
        response = self.response(chunk_size=3)
        result = self.fetch(response)
        self.assertEqual({"count": 1, "results": []}, result)
        self.assertEqual(["clock", "open", "enter"], self.event_names()[:3])
        self.assertEqual(1, self.event_names().count("enter"))
        self.assertGreater(len(self.read_sizes()), 2)
        self.assertEqual({65536}, set(self.read_sizes()))
        self.assertEqual(1, response.closed)
        self.assertEqual(["exit", "parse"], self.event_names()[-2:])

    def test_exact_cap_requires_the_one_byte_eof_probe(self):
        raw = wire()
        response = self.response(raw)
        with patch.object(source, "MAX_PAGE_BYTES", len(raw)):
            self.fetch(response)
        self.assertEqual([len(raw) + 1, 1], self.read_sizes())
        self.assertEqual(1, response.closed)

    def test_cap_plus_one_never_reaches_parser(self):
        raw = wire()
        response = self.response(raw + b" ")
        with (
            patch.object(source, "MAX_PAGE_BYTES", len(raw)),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            self.fetch(response)
        self.assertEqual("source_page_limit", caught.exception.code)
        self.assertEqual([len(raw) + 1], self.read_sizes())
        self.assertNotIn("parse", self.event_names())
        self.assertEqual(1, response.closed)

    def test_declared_length_mismatch_precedes_json_parsing(self):
        for declared, code in (
            (1, "source_http_headers"),
            (3, "source_connection_failed"),
        ):
            with self.subTest(declared=declared):
                response = self.response(
                    b"{}", headers={"Content-Length": str(declared)}
                )
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.fetch(response)
                self.assertEqual(code, caught.exception.code)
                self.assertNotIn("parse", self.event_names())
                self.assertEqual(1, response.closed)

    def test_mid_read_expiry_stops_before_the_next_read(self):
        response = self.response(chunk_size=1)
        with self.assertRaisesRegex(
            source.MetadataSourceError, "^refresh deadline exceeded$"
        ):
            self.fetch(response, ticks=[0, 9, 10])
        self.assertEqual([65536], self.read_sizes())
        self.assertNotIn("parse", self.event_names())
        self.assertEqual(1, response.closed)

    def test_eof_after_deadline_refuses_the_page_before_parsing(self):
        response = self.response()
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.fetch(response, ticks=[0, 1, 9, 10])
        self.assertEqual("timeout", caught.exception.code)
        self.assertNotIn("parse", self.event_names())
        self.assertEqual(1, response.closed)

    def test_exact_cap_does_not_bypass_deadline_before_eof(self):
        raw = wire()
        response = self.response(raw)
        with (
            patch.object(source, "MAX_PAGE_BYTES", len(raw)),
            self.assertRaisesRegex(
                source.MetadataSourceError, "^refresh deadline exceeded$"
            ),
        ):
            self.fetch(response, ticks=[0, 9, 10])
        self.assertEqual([len(raw) + 1], self.read_sizes())
        self.assertEqual(1, response.closed)

    def test_read_error_keeps_original_exception_and_closes_once(self):
        error = OSError("synthetic read failure")
        response = self.response(read_error=error)
        with self.assertRaises(OSError) as caught:
            self.fetch(response)
        self.assertIs(error, caught.exception)
        self.assertEqual(1, response.closed)
        self.assertEqual(("exit", "OSError"), self.events[-1])
        self.assertNotIn("parse", self.event_names())

    def test_open_error_has_no_response_context_or_retry(self):
        error = OSError("synthetic open failure")
        with (
            patch.object(source.time, "monotonic", return_value=0),
            patch.object(source, "_read_page", side_effect=error) as read,
            self.assertRaises(OSError) as caught,
        ):
            source.fetch_page(None, 1, 10)
        self.assertIs(error, caught.exception)
        read.assert_called_once()

    def test_strict_json_failures_escape_only_after_response_exit(self):
        cases = (
            b"\xff",
            b"{",
            b'{"success":true,"result":{},"result":{}}',
            b"NaN",
            b"1e999",
            b"9" * 129,
            b'"\\ud800"',
            b"[" * 33 + b"0" + b"]" * 33,
        )
        for raw in cases:
            with self.subTest(raw=raw[:20]):
                response = self.response(raw)
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.fetch(response)
                self.assertEqual("source_json_invalid", caught.exception.code)
                self.assertEqual(["exit", "parse"], self.event_names()[-2:])
                self.assertEqual(1, response.closed)

    def test_action_success_requires_true_and_result_requires_dict(self):
        cases = (
            (b"[]", "source_action_failed"),
            (wire(success=False), "source_action_failed"),
            (wire(success=1), "source_action_failed"),
            (b'{"success":true}', "source_page_invalid"),
            (b'{"success":true,"result":[]}', "source_page_invalid"),
        )
        for raw, code in cases:
            with self.subTest(raw=raw):
                response = self.response(raw)
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.fetch(response)
                self.assertEqual(code, caught.exception.code)
                self.assertEqual(1, response.closed)

    def test_metadata_https_sets_tls_floor_and_keeps_verification(self):
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        raw, channel = MagicMock(), Mock()
        connection = source._PageConnection(
            urlsplit("https://example.test/"), 10
        )
        with (
            patch.object(source.time, "monotonic", return_value=0),
            patch.object(connection, "_connect_tcp", return_value=raw),
            patch.object(ssl, "create_default_context", return_value=context),
            patch.object(context, "wrap_socket", return_value=channel) as wrap,
        ):
            connection.connect()
        self.assertEqual(ssl.TLSVersion.TLSv1_2, context.minimum_version)
        self.assertEqual(ssl.CERT_REQUIRED, context.verify_mode)
        self.assertTrue(context.check_hostname)
        wrap.assert_called_once_with(
            raw, server_hostname="example.test", do_handshake_on_connect=False
        )
        channel.do_handshake.assert_called_once_with()

    def test_tls_certificate_failure_has_a_closed_diagnostic(self):
        with (
            patch.object(source.time, "monotonic", return_value=0),
            patch.object(
                source,
                "_read_page",
                side_effect=SSLCertVerificationError("private-peer.example"),
            ),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            source.fetch_page(None, 1, 10)
        self.assertEqual("source_tls_certificate", caught.exception.code)
        self.assertNotIn("private-peer.example", str(caught.exception))

    def test_result_dictionary_is_returned_without_copy(self):
        result = {"count": 1, "results": []}
        parser = Mock(return_value={"success": True, "result": result})
        self.assertIs(result, self.fetch(self.response(), parser=parser))
        parser.assert_called_once_with(wire())

    def test_redirect_callback_always_refuses(self):
        with self.assertRaises(source.MetadataSourceError) as caught:
            source.NoRedirect().redirect_request(
                None, None, 302, "Found", {}, "https://example.test/"
            )
        self.assertEqual(
            ("CKAN redirects are not accepted",), caught.exception.args
        )


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def collect(self, pages, *, rows=1, ticks=None):
        self.calls.clear()
        pages = iter(pages)

        def fetch(after_id, count, deadline):
            self.calls.append((after_id, count, deadline))
            page = next(pages)
            if isinstance(page, Exception):
                raise page
            return page

        clock = itertools.repeat(0) if ticks is None else iter(ticks)
        with patch.object(source.time, "monotonic", side_effect=clock):
            return source.collect(fetch, 10, rows=rows)

    def test_invalid_rows_refuse_before_fetch(self):
        for rows in (True, False, 0, 501, "1", None):
            with self.subTest(rows=rows):
                with self.assertRaisesRegex(
                    source.MetadataSourceError, "^page size exceeds its cap$"
                ):
                    self.collect([], rows=rows)
                self.assertEqual([], self.calls)

    def test_expired_deadline_refuses_before_fetch(self):
        with self.assertRaisesRegex(
            source.MetadataSourceError, "^refresh deadline exceeded$"
        ):
            self.collect([], ticks=[10])
        self.assertEqual([], self.calls)

    def test_non_dictionary_page_keeps_invalid_page_diagnostic(self):
        for page in (None, [], 1):
            with self.subTest(page=page):
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.collect([page])
                self.assertEqual("source_page_invalid", caught.exception.code)
                self.assertEqual([(None, 1, 10)], self.calls)

    def test_only_active_files_supply_mapped_fields(self):
        site = replace(BUILT_IN, fields={"language": "resources.language"})
        files = [
            {"language": "eng"},
            {"state": "deleted", "language": "fra"},
        ]
        item = dataset(resources=files)
        pages = [
            {"count": 1, "results": [item]},
            {"count": 0, "results": []},
        ]
        with patch.object(source, "SITE", site):
            records, _ = self.collect(pages)
        self.assertEqual(records[0]["language"], ["eng"])
        self.assertEqual(records[0]["resources"], files[:1])

    def test_large_catalog_names_the_setting_in_the_failure_receipt(self):
        page = {"count": 10001, "results": [dataset()]}
        with self.assertRaisesRegex(
            source.MetadataSourceError, "10001.*site.filter.*10000"
        ) as caught:
            self.collect([page])
        failure = sync.failure_diagnostic(caught.exception)
        self.assertEqual("source_catalog_too_large", failure["error_code"])
        self.assertIn("site.filter", failure["error_description"])
        self.assertIn("10000", failure["error_description"])

    def test_invalid_count_and_results_refuse_before_normalization(self):
        pages = [
            {"count": count, "results": [dataset()]}
            for count in (True, False, -1, 1.0, "1", None)
        ]
        pages.extend(
            {"count": 1, "results": items}
            for items in (None, (), [dataset(), dataset(2)])
        )
        for page in pages:
            with (
                self.subTest(page=page),
                patch.object(
                    source.metadata,
                    "normalize_package",
                    side_effect=AssertionError,
                ),
            ):
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.collect([page])
                self.assertEqual(
                    ("incomplete or oversized CKAN page",),
                    caught.exception.args,
                )

    def test_invalid_second_page_keeps_the_shape_diagnostic(self):
        pages = (
            {"count": 2, "results": [dataset()]},
            {"count": 9, "results": [dataset(2), dataset(3)]},
        )
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.collect(pages)
        self.assertEqual("source_incomplete", caught.exception.code)
        self.assertEqual([(None, 1, 10), (dataset()["id"], 1, 10)], self.calls)

    def test_short_nonfinal_page_still_advances_to_empty_page(self):
        first, second = dataset(), dataset(2)
        with patch.object(source.policy, "MAX_ROWS", 2):
            records, check = self.collect(
                [
                    {"count": 1, "results": [first]},
                    {"count": 2, "results": [second]},
                    {"count": 0, "results": []},
                ],
                rows=2,
            )
        self.assertEqual([first, second], records)
        self.assertEqual(
            {
                "scanned_count": 2,
                "min_delta": -1,
                "max_delta": 1,
                "tolerance": 5,
            },
            check,
        )
        self.assertEqual(
            [(None, 2, 10), (first["id"], 2, 10), (second["id"], 2, 10)],
            self.calls,
        )

    def test_row_cap_applies_across_pages(self):
        with (
            patch.object(source.policy, "MAX_ROWS", 2),
            self.assertRaisesRegex(
                source.MetadataSourceError, "snapshot exceeds"
            ),
        ):
            self.collect(
                [{"count": 1, "results": [dataset(i)]} for i in range(3)]
            )

    def test_multiple_pages_return_original_objects_in_order(self):
        items = [
            dataset(index, unindexed={"n": index}) for index in range(1, 6)
        ]
        pages = [
            {"count": 5, "results": items[:2]},
            {"count": 3, "results": items[2:4]},
            {"count": 1, "results": items[4:]},
            {"count": 0, "results": []},
        ]
        result, _ = self.collect(pages, rows=2)
        self.assertEqual(
            [
                (cursor, 2, 10)
                for cursor in (None, *(items[i]["id"] for i in (1, 3, 4)))
            ],
            self.calls,
        )
        self.assertEqual(5, len(result))
        for expected, actual in zip(items, result):
            self.assertIs(expected, actual)

    def test_invalid_record_rejects_without_normalizer_call(self):
        with patch.object(
            source.metadata, "normalize_package", side_effect=AssertionError
        ):
            with self.assertRaises(source.MetadataSourceError) as caught:
                self.collect([{"count": 1, "results": [None]}])
        self.assertEqual("source_record_invalid", caught.exception.code)

    def test_repeated_and_reversed_ids_are_not_sorted_or_skipped(self):
        for items in ([dataset(), dataset()], [dataset(2), dataset()]):
            with self.subTest(ids=[item["id"] for item in items]):
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.collect([{"count": 2, "results": items}], rows=2)
                self.assertEqual(
                    ("CKAN IDs are repeated or not in stable order",),
                    caught.exception.args,
                )
                self.assertEqual([(None, 2, 10)], self.calls)

    def test_record_normalization_error_precedes_duplicate_id(self):
        items = [dataset(), dataset(private=True)]
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.collect([{"count": 2, "results": items}], rows=2)
        self.assertEqual("source_record_invalid", caught.exception.code)

    def test_no_id_or_a_record_that_is_not_public_stops_the_download(self):
        for item in (
            None,
            {},
            dataset(id=None),
            dataset(id="water"),
            dataset(private=True),
            dataset(private=None),
            dataset(state="deleted"),
            dataset(private=True, language="eng"),
        ):
            # The size of a record doesn't hide that it isn't public.
            for limit in (source.policy.MAX_LINE_BYTES, 1):
                with (
                    self.subTest(item=item, limit=limit),
                    patch.object(source.policy, "MAX_LINE_BYTES", limit),
                    self.assertRaises(source.MetadataSourceError) as caught,
                ):
                    self.collect([{"count": 1, "results": [item]}])
                self.assertEqual(
                    "source_record_invalid", caught.exception.code
                )

    def collect_with_bad(self, bad, total):
        items = [
            dataset(number, **({"language": "eng"} if number <= bad else {}))
            for number in range(1, total + 1)
        ]
        pages = [
            {"count": total - start, "results": items[start : start + 500]}
            for start in range(0, total + 500, 500)
        ]
        pages[-1]["count"] = 0
        return items, self.collect(pages, rows=500)

    def test_bad_records_are_skipped_and_counted(self):
        items, (records, check) = self.collect_with_bad(5, 6)
        self.assertEqual([items[-1]], records)
        self.assertEqual(5, check["refused_records"])
        self.assertEqual(
            [item["id"] for item in items[:5]], check["refused_record_ids"]
        )
        self.assertEqual(
            {"language must be an array": 5}, check["refused_reasons"]
        )
        self.assertNotIn("oversized_records", check)

    def test_a_reason_does_not_name_the_record(self):
        items = [
            dataset(1, resources=[1]),
            dataset(2, type="harvest"),
            dataset(3),
        ]
        _, check = self.collect(
            [{"count": 3, "results": items}, {"count": 0, "results": []}],
            rows=3,
        )
        self.assertEqual(
            {
                "resources for <id> must contain objects": 1,
                "every dataset must have type=dataset": 1,
            },
            check["refused_reasons"],
        )

    def test_too_many_bad_records_stop_the_download(self):
        self.collect_with_bad(20, 1000)
        for bad, total in ((6, 299), (21, 1000), (6, 6)):
            with (
                self.subTest(bad=bad, total=total),
                self.assertRaises(source.MetadataSourceError) as caught,
            ):
                self.collect_with_bad(bad, total)
            error = caught.exception
            self.assertEqual("source_record_invalid", error.code)
            [check] = error.count_checks
            self.assertEqual(bad, check["refused_records"])
            self.assertEqual(min(bad, 20), len(check["refused_record_ids"]))

    def test_records_that_are_too_large_count_as_bad_too(self):
        small = [dataset(number) for number in range(1, 5)]
        large = [dataset(n, unindexed="x" * 99) for n in range(5, 8)]
        odd = [dataset(n, language="eng") for n in range(8, 11)]
        limit = len(source.canonical(small[0])) + 50
        with (
            patch.object(source.policy, "MAX_LINE_BYTES", limit),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            self.collect(
                [
                    {"count": 10, "results": [*small, *large, *odd]},
                    {"count": 0, "results": []},
                ],
                rows=10,
            )
        self.assertEqual("source_record_invalid", caught.exception.code)
        [check] = caught.exception.count_checks
        self.assertEqual(
            (3, 3), (check["oversized_records"], check["refused_records"])
        )

    def test_cursor_must_exclude_the_previous_page_boundary(self):
        page = {"count": 1, "results": [dataset()]}
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.collect([page, page])
        self.assertEqual("source_id_order", caught.exception.code)
        self.assertEqual([(None, 1, 10), (dataset()["id"], 1, 10)], self.calls)

    def test_line_limit_counts_original_utf8_bytes_and_newline(self):
        item, other = dataset(unindexed="水"), dataset(2)
        size = len(source.canonical(item) + b"\n")
        pages = [
            {"count": 2, "results": [item]},
            {"count": 1, "results": [other]},
            {"count": 0, "results": []},
        ]
        with patch.object(source.policy, "MAX_LINE_BYTES", size):
            records, _ = self.collect(pages)
            self.assertIs(item, records[0])
        with patch.object(source.policy, "MAX_LINE_BYTES", size - 1):
            records, check = self.collect(pages)
            self.assertEqual([other], records)
            self.assertEqual(1, check["oversized_records"])
            self.assertEqual([item["id"]], check["oversized_record_ids"])
            self.assertEqual((0, 0), (check["min_delta"], check["max_delta"]))
            self.assertEqual(
                [None, item["id"], other["id"]], [c[0] for c in self.calls]
            )

    def test_collection_skips_township_membership(self):
        item = dataset(
            spatial={"type": "Point", "coordinates": [121.3, 24.56]}
        )
        pages = [{"count": 1, "results": [item]}, {"count": 0, "results": []}]
        with patch.object(
            spatial, "_intersecting_townships", side_effect=AssertionError
        ):
            records, _ = self.collect(pages)
            source._stored_record(item)
        self.assertEqual([item], records)

    def collect_large(self, large):
        """Read 1,200 records, some of them too large for one page of 500."""
        items = [
            dataset(n, unindexed="x" * large.get(n, 0)) for n in range(1, 1201)
        ]
        limit = 600 * len(source.canonical(items[0]))
        asked = []

        def fetch(after_id, rows, _deadline, *, only_id=False):
            asked.append(rows)
            page = keyset_page(items, after_id, rows)
            if only_id:
                page["results"] = [{"id": r["id"]} for r in page["results"]]
            if len(source.canonical(page)) > limit:
                raise source.MetadataSourceError(
                    "too large", code="source_page_limit"
                )
            return page

        with patch.object(source.policy, "MAX_LINE_BYTES", limit // 8):
            records, check = source.collect(fetch, float("inf"))
        return items, records, check, asked

    def test_a_record_larger_than_a_page_is_left_out_and_named(self):
        items, records, check, asked = self.collect_large({700: 10**6})
        self.assertEqual(items[:699] + items[700:], records)
        self.assertEqual([items[699]["id"]], check["oversized_record_ids"])
        self.assertEqual((0, 0), (check["min_delta"], check["max_delta"]))
        # A normal scan asks four times. Finding the record halves the page.
        self.assertEqual(500, asked[0])
        self.assertEqual([500, 250, 125, 63, 31, 16], asked[1:7])
        self.assertLessEqual(len(asked), 4 + 12)

    def test_large_records_that_fit_into_smaller_pages_are_read(self):
        sizes = dict.fromkeys(range(601, 610), 8_000)
        items, records, check, _ = self.collect_large(sizes)
        self.assertEqual(items, records)
        self.assertNotIn("oversized_records", check)

    def test_smaller_pages_keep_the_delay_between_requests(self):
        replies = [
            source.MetadataSourceError("", code="source_page_limit"),
            keyset_page([{"id": dataset()["id"]}], None, 1),
            keyset_page([], None, 1),
        ]
        with (
            patch.object(source, "_fetch_result", side_effect=replies) as sent,
            patch.object(source, "time", wraps=source.time) as clock,
        ):
            clock.monotonic.return_value = 0
            fetch, _ = source._paced_fetches()
            with self.assertRaises(source.MetadataSourceError):
                source.collect(fetch, 1000, rows=1)
        self.assertEqual(2, clock.sleep.call_count)
        queries = [call.args[0].full_url for call in sent.call_args_list]
        self.assertEqual(
            [False, True, False], ["fl=id" in query for query in queries]
        )

    def test_receipt_bounds_the_number_of_oversized_record_ids(self):
        items = [
            dataset(number, unindexed="水" * 100) for number in range(1, 24)
        ]
        last = dataset(24)
        rows = [*items, last]
        pages = [
            {"count": len(rows), "results": rows},
            {"count": 0, "results": []},
        ]
        with (
            patch.object(
                source.policy,
                "MAX_LINE_BYTES",
                len(source.canonical(last)) + 1,
            ),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            self.collect(pages, rows=len(rows))
        [check] = caught.exception.count_checks
        self.assertEqual(23, check["oversized_records"])
        self.assertEqual(
            [item["id"] for item in items[:20]], check["oversized_record_ids"]
        )

    def test_expanded_limit_counts_skipped_records(self):
        first, last = dataset(unindexed="水" * 100), dataset(2)
        first_size = len(source.canonical(first)) + 1
        limit = first_size + len(source.canonical(last))
        with (
            patch.object(source.policy, "MAX_LINE_BYTES", first_size - 1),
            patch.object(source.policy, "MAX_EXPANDED_BYTES", limit),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            self.collect(
                [
                    {"count": 2, "results": [first]},
                    {"count": 1, "results": [last]},
                ]
            )
        self.assertEqual("source_snapshot_limit", caught.exception.code)
        self.assertEqual([(None, 1, 10), (first["id"], 1, 10)], self.calls)

    def test_expanded_limit_counts_both_pages_without_dropping_items(self):
        items = [dataset(), dataset(2)]
        size = sum(len(source.canonical(item) + b"\n") for item in items)
        pages = [
            {"count": 2 - i, "results": [item]} for i, item in enumerate(items)
        ]
        pages.append({"count": 0, "results": []})
        with patch.object(source.policy, "MAX_EXPANDED_BYTES", size):
            self.assertEqual(items, self.collect(pages)[0])
        with (
            patch.object(source.policy, "MAX_EXPANDED_BYTES", size - 1),
            self.assertRaisesRegex(
                source.MetadataSourceError, "snapshot exceeds its byte limit"
            ),
        ):
            self.collect(pages)
        self.assertEqual([(None, 1, 10), (dataset()["id"], 1, 10)], self.calls)

    def test_clock_expiry_before_second_page_does_not_fetch_it(self):
        with self.assertRaisesRegex(
            source.MetadataSourceError, "^refresh deadline exceeded$"
        ):
            self.collect([{"count": 2, "results": [dataset()]}], ticks=[0, 10])
        self.assertEqual([(None, 1, 10)], self.calls)

    def test_fetch_error_is_not_retried_or_translated(self):
        error = OSError("synthetic metadata fetch failure")
        with self.assertRaises(OSError) as caught:
            self.collect([error])
        self.assertIs(error, caught.exception)
        self.assertEqual([(None, 1, 10)], self.calls)


class StabilityTests(unittest.TestCase):
    def setUp(self):
        self.first = dataset()
        self.page = keyset_page([self.first], None, source.PAGE_ROWS)
        self.empty = keyset_page([], None, source.PAGE_ROWS)

    def stable(self, pages):
        pages = iter(pages)
        self.calls = []

        def fetch(after_id, rows, deadline):
            self.calls.append((after_id, rows, deadline))
            page = next(pages)
            if isinstance(page, Exception):
                raise page
            return page

        with patch.object(source.time, "monotonic", return_value=0):
            return source.stable_download(10, fetch)

    def test_both_scans_must_refuse_the_same_records(self):
        bad, good = dataset(2, language="eng"), dataset(2)
        for second in (good, dataset(2, language=5, keywords="a")):
            pages = [
                keyset_page([self.first, bad], None, source.PAGE_ROWS),
                self.empty,
                keyset_page([self.first, second], None, source.PAGE_ROWS),
                self.empty,
            ]
            with (
                self.subTest(second=second),
                self.assertRaises(source.MetadataSourceError) as caught,
            ):
                self.stable(pages)
            self.assertEqual("source_content_changed", caught.exception.code)

    def test_a_failed_second_scan_keeps_the_counts_of_both(self):
        good = [self.first, *map(dataset, range(2, 8))]
        bad = [self.first, *(dataset(n, language="eng") for n in range(2, 8))]
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.stable(
                [
                    keyset_page(good, None, source.PAGE_ROWS),
                    self.empty,
                    keyset_page(bad, None, source.PAGE_ROWS),
                    self.empty,
                ]
            )
        self.assertEqual("source_record_invalid", caught.exception.code)
        self.assertEqual(
            [(7, None), (7, 6)],
            [
                (check["scanned_count"], check.get("refused_records"))
                for check in caught.exception.count_checks
            ],
        )

    def test_a_timeout_in_the_second_scan_keeps_what_it_had(self):
        page = keyset_page(
            [self.first, dataset(2, language="eng")], None, source.PAGE_ROWS
        )
        fetch = Mock(side_effect=[page, self.empty, page, TimeoutError()])
        with (
            patch.object(source.time, "monotonic", return_value=0),
            self.assertRaises(TimeoutError) as caught,
        ):
            source.stable_download(10, fetch)
        complete, partial = caught.exception.count_checks
        self.assertEqual(
            {**partial, "min_delta": 0, "max_delta": 0, "tolerance": 5},
            complete,
        )
        self.assertEqual([dataset(2)["id"]], partial["refused_record_ids"])

    def test_scan_rejects_changes_in_oversized_record_membership(self):
        large_field = "水" * 100
        first = [self.first, dataset(2, unindexed=large_field)]
        second = [self.first, dataset(3, unindexed=large_field)]
        pages = [
            keyset_page(first, None, source.PAGE_ROWS),
            self.empty,
            keyset_page(second, None, source.PAGE_ROWS),
            self.empty,
        ]
        with (
            patch.object(
                source.policy,
                "MAX_LINE_BYTES",
                len(source.canonical(self.first)) + 1,
            ),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            self.stable(pages)
        self.assertEqual("source_content_changed", caught.exception.code)
        self.assertEqual(
            [1, 1],
            [
                row["oversized_records"]
                for row in caught.exception.count_checks
            ],
        )

    def test_two_complete_scans_accept_alternating_counts(self):
        first = [dataset(index) for index in range(1, 502)]
        second = [dict(item) for item in first]
        cursors = [None, first[499]["id"], first[-1]["id"]]
        pages = []
        for items in (first, second):
            for cursor in cursors:
                page = keyset_page(items, cursor, source.PAGE_ROWS)
                if page["results"]:
                    page["count"] += len(pages) % 2
                pages.append(page)
        records, checks = self.stable(pages)
        self.assertEqual(501, len(records))
        for expected, actual in zip(first, records):
            self.assertIs(expected, actual)
        self.assertEqual(
            [(cursor, 500, 10) for cursor in cursors] * 2, self.calls
        )
        self.assertEqual(
            [
                {
                    "scanned_count": 501,
                    "min_delta": 0,
                    "max_delta": 1,
                    "tolerance": 5,
                }
            ]
            * 2,
            checks,
        )

    def test_count_tolerance_scales_with_scan_size(self):
        items = [dataset(index) for index in range(1400)]

        def fetch(after_id, rows, _deadline):
            page = keyset_page(items, after_id, rows)
            if page["results"]:
                page["count"] += 7
            return page

        with patch.object(source.time, "monotonic", return_value=0):
            records, checks = source.stable_download(10, fetch)
        self.assertEqual(items, records)
        self.assertEqual([7, 7], [check["tolerance"] for check in checks])
        self.assertEqual([7, 7], [check["max_delta"] for check in checks])

    def test_excessive_count_difference_fails_after_two_complete_scans(self):
        page = {**self.page, "count": 7}
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.stable([page, self.empty] * 2)
        self.assertEqual("source_count_changed", caught.exception.code)
        self.assertEqual(
            [
                {
                    "scanned_count": 1,
                    "min_delta": 0,
                    "max_delta": 6,
                    "tolerance": 5,
                }
            ]
            * 2,
            caught.exception.count_checks,
        )

    def test_changed_unindexed_metadata_rejects_after_both_scans(self):
        changed = {"count": 1, "results": [dataset(unindexed="after")]}
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.stable([self.page, self.empty, changed, self.empty])
        self.assertEqual("source_content_changed", caught.exception.code)
        self.assertEqual(
            [(None, 500, 10), (self.first["id"], 500, 10)] * 2, self.calls
        )

    def test_same_count_with_different_ids_rejects_after_both_scans(self):
        replacement = {"count": 1, "results": [dataset(2)]}
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.stable([self.page, self.empty, replacement, self.empty])
        self.assertEqual("source_content_changed", caught.exception.code)

    def test_transport_error_is_preserved_and_ends_the_scan(self):
        prefixes = ([], [self.page], [self.page, self.empty])
        for error in (OSError("synthetic IO"), TimeoutError("synthetic time")):
            for prefix in prefixes:
                with self.subTest(error=type(error), good_pages=len(prefix)):
                    with self.assertRaises(type(error)) as caught:
                        self.stable([*prefix, error])
                    self.assertIs(error, caught.exception)
                    self.assertEqual(len(prefix) + 1, len(self.calls))

    def test_changed_scan_count_and_empty_catalog_have_closed_codes(self):
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.stable(
                [
                    self.page,
                    self.empty,
                    {"count": 2, "results": [dataset(), dataset(2)]},
                    self.empty,
                ]
            )
        self.assertEqual("source_count_changed", caught.exception.code)
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.stable([self.empty])
        self.assertEqual("source_incomplete", caught.exception.code)

    def test_production_transport_is_paced_across_both_scans(self):
        now = [0.0]
        started = []

        def fetch(after_id, rows, _deadline):
            started.append(now[0])
            now[0] += 0.0625
            return keyset_page([self.first], after_id, rows)

        def sleep(delay):
            now[0] += delay

        with (
            patch.object(source.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(source.time, "sleep", side_effect=sleep),
            patch.object(source, "fetch_page", side_effect=fetch) as transport,
        ):
            records, _ = source.stable_download(40)
        self.assertEqual([self.first], records)
        self.assertEqual([0, 10.0625, 20.125, 30.1875], started)
        self.assertEqual(
            [(None, 500, 40), (self.first["id"], 500, 40)] * 2,
            [call.args for call in transport.call_args_list],
        )

    def test_production_transport_confirms_disputed_membership(self):
        disputed = dataset(2)
        pages = [
            self.page,
            self.empty,
            keyset_page([self.first, disputed], None, source.PAGE_ROWS),
            self.empty,
        ]
        fetch_package = Mock(return_value=disputed)
        reconciliation = source.Reconciliation()
        with (
            patch.object(source.time, "monotonic", return_value=0),
            patch.object(
                source,
                "_paced_fetches",
                return_value=(Mock(side_effect=pages), fetch_package),
            ),
        ):
            records, checks = source.stable_download(
                10, reconciliation=reconciliation
            )

        fetch_package.assert_called_once_with(disputed["id"], 10)
        self.assertEqual([self.first, disputed], records)
        self.assertEqual([disputed["id"]], reconciliation.confirmed)
        self.assertEqual(1, checks[-1]["reconciled_ids"])

    def test_with_a_filter_a_difference_repeats_the_download(self):
        # The second record can have left the filter since the first scan.
        pages = [
            keyset_page([self.first, dataset(2)], None, source.PAGE_ROWS),
            self.empty,
            self.page,
            self.empty,
        ]
        fetch_package = Mock(return_value=dataset(2))
        filtered = replace(source.SITE, filter="organization:parks")
        with (
            patch.object(source, "SITE", filtered),
            patch.object(source.time, "monotonic", return_value=0),
            patch.object(
                source,
                "_paced_fetches",
                return_value=(Mock(side_effect=pages), fetch_package),
            ),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            source.stable_download(10)
        self.assertIn(caught.exception.code, sync.CONSISTENCY_RETRY_CODES)
        fetch_package.assert_not_called()

    def test_pacing_never_sleeps_or_fetches_past_deadline(self):
        with (
            patch.object(source.time, "monotonic", return_value=0),
            patch.object(source.time, "sleep") as sleep,
            patch.object(
                source, "fetch_page", return_value=self.page
            ) as fetch,
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            source.stable_download(10)
        self.assertEqual("timeout", caught.exception.code)
        fetch.assert_called_once_with(None, 500, 10)
        sleep.assert_not_called()

    def test_observation_times_both_scans_without_copying_records(self):
        fetch = Mock(side_effect=[self.page, self.empty] * 2)
        with (
            patch.object(source.time, "monotonic", return_value=0),
            patch.object(source.time, "time", side_effect=[1000, 1002]),
        ):
            records, interval, _ = source.observed_download(10, fetch)
        self.assertIs(self.first, records[0])
        self.assertEqual((1000, 1002), interval)
        self.assertEqual(4, fetch.call_count)

    def test_observation_rejects_invalid_and_reversed_operator_clocks(self):
        for value in (True, -1, float("nan"), float("inf"), "1000"):
            with self.subTest(value=value):
                fetch = Mock()
                with (
                    patch.object(source.time, "time", return_value=value),
                    self.assertRaises(source.MetadataSourceError) as caught,
                ):
                    source.observed_download(10, fetch)
                self.assertEqual("clock_invalid", caught.exception.code)
                fetch.assert_not_called()
        with (
            patch.object(source.time, "time", side_effect=[1002, 1000]),
            patch.object(source.time, "monotonic", return_value=0),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            source.observed_download(
                10, Mock(side_effect=[self.page, self.empty] * 2)
            )
        self.assertEqual("clock_reversed", caught.exception.code)

    def observe(self, fetch_times, *, completion_tick=None, second=None):
        now = [0]
        second = self.page if second is None else second
        pages = iter([self.page, self.empty, second, self.empty])
        times = iter(fetch_times)
        operator = iter([1000, 1002])

        def fetch(after_id, rows, deadline):
            now[0] = next(times)
            return next(pages)

        def operator_clock():
            value = next(operator)
            if value == 1002 and completion_tick is not None:
                now[0] = completion_tick
            return value

        with (
            patch.object(source.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(source.time, "time", side_effect=operator_clock),
        ):
            return source.observed_download(11, fetch)

    def test_in_time_repeat_scans_and_completion_succeed(self):
        records, interval, _ = self.observe(
            (0, 10, 10, 10), completion_tick=10
        )
        self.assertEqual([self.first], records)
        self.assertEqual((1000, 1002), interval)

    def test_late_final_page_rejects_even_with_valid_matching_record(self):
        for fetch_times in ((0, 10, 10, 12), (0, 12, 12, 12)):
            with self.subTest(fetch_times=fetch_times):
                with self.assertRaises(source.MetadataSourceError) as caught:
                    self.observe(fetch_times)
                self.assertEqual("timeout", caught.exception.code)

    def test_late_completed_observation_rejects(self):
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.observe((0, 10, 10, 10), completion_tick=11)
        self.assertEqual("timeout", caught.exception.code)

    def test_existing_failures_keep_precedence_over_late_deadline(self):
        changed = {"count": 1, "results": [dataset(unindexed="after")]}
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.observe((0, 10, 10, 12), second=changed)
        self.assertEqual("source_content_changed", caught.exception.code)
        with self.assertRaises(source.MetadataSourceError) as caught:
            self.observe((0, 10, 12, 12), second=self.empty)
        self.assertEqual("source_incomplete", caught.exception.code)


class JsonContractTests(unittest.TestCase):
    def test_canonical_is_utf8_sorted_and_has_no_newline(self):
        self.assertEqual(
            '{"a":1,"主題":"水"}'.encode(),
            source.canonical({"主題": "水", "a": 1}),
        )
        with self.assertRaises(ValueError):
            source.canonical({"number": float("nan")})

    def test_strict_json_accepts_exact_depth_and_number_token_caps(self):
        self.assertEqual(int("9" * 128), source.strict_json(b"9" * 128))
        nested = 0
        for _ in range(32):
            nested = [nested]
        self.assertEqual(
            nested, source.strict_json(b"[" * 32 + b"0" + b"]" * 32)
        )

    def test_record_digest_uses_raw_canonical_lines(self):
        items = [dataset(unindexed="水"), dataset(2, unindexed="土")]
        expected = hashlib.sha256(
            b"".join(source.canonical(item) + b"\n" for item in items)
        ).hexdigest()
        self.assertEqual(expected, source.records_digest(items))


if __name__ == "__main__":
    unittest.main()
