"""Anonymous HTTP, deadlines and CKAN actions with synthetic responses."""

import contextlib
import itertools
import socket
import ssl
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from ssl import SSLCertVerificationError
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from depositarai.catalog.build.codec import strict_json
from depositarai.operations.metadata_sync import (
    ckan,
    download,
    scan_pair,
    transport,
)
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from tests.metadata_sync.fixtures import Response, dataset, wire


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
            ckan, "ENDPOINT", f"http://127.0.0.1:{server.server_port}/"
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
                transport, "time", SimpleNamespace(monotonic=lambda: now)
            ),
            patch.object(
                transport, "_PageConnection", return_value=connection
            ),
            patch.object(
                transport,
                "Thread",
                side_effect=lambda *, target, daemon: SimpleNamespace(
                    start=target
                ),
            ),
            patch.object(response, "read1", side_effect=receive_body) as body,
            self.assertRaises(MetadataSourceError) as caught,
        ):
            ckan.fetch_page(None, 1, deadline)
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
            patch.object(time, "sleep"),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            download.Download(time.monotonic() + 60, retry=True).acquire(None)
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
            return transport.fetch_file(
                ckan.ENDPOINT + path, time.monotonic() + 30, limit=limit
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
                    patch.object(transport, "FILE_TIMEOUT_SECONDS", 0.5),
                    self.assertRaises(MetadataSourceError) as caught,
                ):
                    fetch(path, **options)
                self.assertEqual(code, caught.exception.code)
        self.assertEqual({transport.USER_AGENT}, set(agents))
        self.assertEqual(4, len(agents))

    def test_a_file_is_empty_only_if_the_site_says_so(self):
        def write_response(handler):
            handler.send_response(200)
            if handler.path == "/empty.pdf":
                handler.send_header("Content-Length", "0")
            handler.end_headers()

        def fetch(path):
            return transport.fetch_file(
                ckan.ENDPOINT + path, time.monotonic() + 30, limit=4
            )

        with self.serve(write_response):
            self.assertEqual(b"", fetch("empty.pdf"))
            with self.assertRaises(MetadataSourceError) as caught:
                fetch("cut.pdf")
        self.assertEqual("source_length_missing", caught.exception.code)

    def test_expired_dns_can_finish_without_opening_a_socket(self):
        release = threading.Event()
        entered = threading.Event()
        finished = threading.Event()
        finish = transport._PageConnection.finish
        clock = Mock(return_value=0.0)
        result = transport.Future()
        wait = result.result

        def expire(timeout):
            self.assertEqual(1, timeout)
            self.assertTrue(entered.wait(20))
            clock.return_value = 1.0
            return wait(timeout=0)

        def resolve(*_args, **_kwargs):
            entered.set()
            release.wait()
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("", 80))]

        def close(connection):
            finish(connection)
            if finished.is_set():
                raise AssertionError("connection closed twice")
            finished.set()

        with (
            patch.object(socket, "getaddrinfo", side_effect=resolve),
            patch.object(socket, "socket") as open_socket,
            patch.object(transport, "time", SimpleNamespace(monotonic=clock)),
            patch.object(transport, "Future", return_value=result),
            patch.object(result, "result", side_effect=expire),
            patch.object(transport._PageConnection, "finish", close),
        ):
            try:
                with self.assertRaises(MetadataSourceError) as caught:
                    ckan.fetch_page(None, 1, 1.0)
                self.assertEqual("timeout", caught.exception.code)
                self.assertTrue(entered.is_set())
                self.assertFalse(finished.is_set())
            finally:
                release.set()
                self.assertTrue(finished.wait(20))
            open_socket.assert_not_called()
            with self.assertRaisesRegex(MetadataSourceError, "deadline"):
                wait(timeout=20)


class FetchPageTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.deadline = 10

    def response(self, raw=None, **options):
        return Response(wire() if raw is None else raw, self.events, **options)

    def fetch(self, response, *, ticks=None, parser=None, after_id=None):
        self.events.clear()
        ticks = itertools.repeat(0.0) if ticks is None else iter(ticks)
        parse = strict_json if parser is None else parser

        def clock():
            value = next(ticks)
            self.events.append(("clock", value))
            return value

        def read_page(request, deadline):
            self.events.append(("open", deadline))
            return transport._request_body(connection, request, deadline)

        def parse_response(raw):
            self.events.append(("parse", raw))
            return parse(raw)

        connection = Mock()
        connection.getresponse.return_value = response
        self.connection = connection
        with (
            patch.object(
                transport, "read_page", side_effect=read_page
            ) as read,
            patch.object(time, "monotonic", side_effect=clock) as timer,
            patch.object(ckan, "strict_json", side_effect=parse_response),
        ):
            self.read, self.timer = read, timer
            return ckan.fetch_page(after_id, 3, self.deadline)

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
        for path, target in (
            ("/%252525E9%2b.pdf", b"/%252525E9%2b.pdf"),
            ("/%25E.pdf", b"/%25E.pdf"),
            ("/水%20溫.csv", b"/%E6%B0%B4%20%E6%BA%AB.csv"),
            ("/a b.pdf", b"/a%20b.pdf"),
        ):
            connection = HTTPConnection("example.org")
            with (
                self.subTest(path=path),
                patch.object(transport, "read_page") as read,
                patch.object(connection, "send") as send,
                patch.object(connection, "getresponse") as response,
            ):
                transport.fetch_file(
                    "https://example.org" + path, self.deadline, limit=100
                )
                request = read.call_args.args[0]
                reply = response.return_value.__enter__.return_value
                reply.status = 302
                reply.headers = {"Location": "/other.pdf"}
                with self.assertRaises(MetadataSourceError) as caught:
                    transport._request_body(connection, request, self.deadline)
                self.assertEqual(302, caught.exception.http_status)
                send.assert_called_once()
                line = send.call_args.args[0].splitlines()[0]
                self.assertEqual(b"GET " + target + b" HTTP/1.1", line)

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
            MetadataSourceError, "^refresh deadline exceeded$"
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
                with self.assertRaises(MetadataSourceError) as caught:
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
                self.assertRaises(MetadataSourceError) as caught,
            ):
                transport._request_body(
                    connection, MagicMock(), time.monotonic() + 5
                )
            error = caught.exception
            self.assertEqual((error.code, error.http_status), (code, status))

    def test_a_later_success_forgets_the_status_of_the_refusal(self):
        refused = MetadataSourceError(
            "busy", code="source_http_5xx", http_status=503
        )
        attempt = download.Download(time.monotonic() + 60, retry=True)
        with (
            patch.object(
                scan_pair,
                "observed_download",
                side_effect=[refused, ([], 1, {})],
            ),
            patch.object(time, "sleep"),
        ):
            attempt.acquire(None)
        fields = attempt.receipt_fields()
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
                    MetadataSourceError, "response headers"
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
                with self.assertRaises(MetadataSourceError) as caught:
                    self.fetch(response)
                self.assertEqual("source_page_limit", caught.exception.code)
                self.assertEqual([], self.read_sizes())
                self.assertEqual(1, response.closed)

    def test_zero_declared_length_reaches_post_close_json_error(self):
        response = self.response(b"", headers={"Content-Length": "0"})
        with self.assertRaises(MetadataSourceError) as caught:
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
        response = self.response(
            raw, headers={"Content-Length": str(len(raw))}
        )
        with patch.object(transport, "MAX_PAGE_BYTES", len(raw)):
            self.fetch(response)
        self.assertEqual([len(raw) + 1, 1], self.read_sizes())
        self.assertEqual(1, response.closed)

    def test_cap_plus_one_never_reaches_parser(self):
        raw = wire()
        response = self.response(raw + b" ")
        with (
            patch.object(transport, "MAX_PAGE_BYTES", len(raw)),
            self.assertRaises(MetadataSourceError) as caught,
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
                with self.assertRaises(MetadataSourceError) as caught:
                    self.fetch(response)
                self.assertEqual(code, caught.exception.code)
                self.assertNotIn("parse", self.event_names())
                self.assertEqual(1, response.closed)

    def test_mid_read_expiry_stops_before_the_next_read(self):
        response = self.response(chunk_size=1)
        with self.assertRaisesRegex(
            MetadataSourceError, "^refresh deadline exceeded$"
        ):
            self.fetch(response, ticks=[0, 9, 10])
        self.assertEqual([65536], self.read_sizes())
        self.assertNotIn("parse", self.event_names())
        self.assertEqual(1, response.closed)

    def test_eof_after_deadline_refuses_the_page_before_parsing(self):
        response = self.response()
        with self.assertRaises(MetadataSourceError) as caught:
            self.fetch(response, ticks=[0, 1, 9, 10])
        self.assertEqual("timeout", caught.exception.code)
        self.assertNotIn("parse", self.event_names())
        self.assertEqual(1, response.closed)

    def test_exact_cap_does_not_bypass_deadline_before_eof(self):
        raw = wire()
        response = self.response(raw)
        with (
            patch.object(transport, "MAX_PAGE_BYTES", len(raw)),
            self.assertRaisesRegex(
                MetadataSourceError, "^refresh deadline exceeded$"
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
            patch.object(time, "monotonic", return_value=0),
            patch.object(transport, "read_page", side_effect=error) as read,
            self.assertRaises(OSError) as caught,
        ):
            ckan.fetch_page(None, 1, 10)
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
                with self.assertRaises(MetadataSourceError) as caught:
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
                with self.assertRaises(MetadataSourceError) as caught:
                    self.fetch(response)
                self.assertEqual(code, caught.exception.code)
                self.assertEqual(1, response.closed)

    def test_metadata_https_sets_tls_floor_and_keeps_verification(self):
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        raw, channel = MagicMock(), Mock()
        connection = transport._PageConnection(
            urlsplit("https://example.test/"), 10
        )
        with (
            patch.object(time, "monotonic", return_value=0),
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
            patch.object(time, "monotonic", return_value=0),
            patch.object(
                transport,
                "read_page",
                side_effect=SSLCertVerificationError("private-peer.example"),
            ),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            ckan.fetch_page(None, 1, 10)
        self.assertEqual("source_tls_certificate", caught.exception.code)
        self.assertNotIn("private-peer.example", str(caught.exception))

    def test_result_dictionary_is_returned_without_copy(self):
        result = {"count": 1, "results": []}
        parser = Mock(return_value={"success": True, "result": result})
        self.assertIs(result, self.fetch(self.response(), parser=parser))
        parser.assert_called_once_with(wire())

    def test_redirect_callback_always_refuses(self):
        with self.assertRaises(MetadataSourceError) as caught:
            transport.NoRedirect().redirect_request(
                None, None, 302, "Found", {}, "https://example.test/"
            )
        self.assertEqual(
            ("CKAN redirects are not accepted",), caught.exception.args
        )
