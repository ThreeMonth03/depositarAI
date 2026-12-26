"""Operator transport contracts; fake HTTP and loopback-only real TLS."""

from __future__ import annotations

import base64
import http.server
import io
import json
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from depositarai.catalog.index_name import catalog_index, scoped_query_user
from depositarai.operations.catalog import transport

INDEX = catalog_index("a" * 64)
QUERY_USER = scoped_query_user(INDEX)
PEER = "172.30.0.2"
PASSWORD = "a" * 64


class Response:
    def __init__(self, body=b'{"ok":true}', *, status=200, headers=None):
        self.status = status
        self.body = io.BytesIO(body)
        self.closed = False
        self.close_count = 0
        self.headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
            **(headers or {}),
        }

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def isclosed(self):
        return self.closed

    def close(self):
        self.closed = True
        self.close_count += 1
        self.body.close()

    def read1(self, count):
        data = self.body.read(count)
        self.closed = self.body.tell() == len(self.body.getvalue())
        return data


class OperatorTransportTests(unittest.TestCase):
    def setUp(self):
        self.context = Mock()
        self.context_patch = patch.object(transport.ssl, "SSLContext")
        self.context_patch.start().return_value = self.context
        self.addCleanup(self.context_patch.stop)
        self.response = Response()
        self.connection = Mock()
        self.connection.getresponse.side_effect = lambda: self.response
        self.factory_patch = patch.object(transport, "_PinnedHTTPSConnection")
        self.factory = self.factory_patch.start()
        self.factory.return_value = self.connection
        self.addCleanup(self.factory_patch.stop)
        self.client = transport.OpenSearchClient(
            PEER, b"synthetic CA", PASSWORD
        )

    def request(self, **kwargs):
        return self.client.request(
            "POST", "/" + INDEX + "/_search", {}, **kwargs
        )

    def test_build_client_can_seal_only_its_own_index(self):
        client = transport.OpenSearchClient(
            PEER, b"synthetic CA", PASSWORD, build_index=INDEX
        )
        other = catalog_index("b" * 64)
        for method, path in (
            ("PUT", f"/{other}/_block/write"),
            ("POST", f"/{other}/_bulk"),
            ("DELETE", f"/{INDEX}"),
        ):
            with self.assertRaises(transport.TransportError):
                client.request(method, path, None)
        self.factory.assert_not_called()
        client.request("PUT", f"/{INDEX}/_block/write", None)
        self.factory.assert_called_once()

    def test_tls_context_enforces_hostname_and_certificate(self):
        self.context.load_verify_locations.assert_called_once_with(
            cadata="synthetic CA"
        )
        self.assertIs(self.context.check_hostname, True)
        self.assertEqual(ssl.CERT_REQUIRED, self.context.verify_mode)

    def test_success_uses_fixed_peer_no_url_and_private_auth(self):
        self.assertEqual((200, {"ok": True}), self.request())
        self.factory.assert_called_once()
        self.assertEqual((PEER,), self.factory.call_args.args)
        kwargs = self.connection.request.call_args.kwargs
        self.assertEqual(b"{}\n", kwargs["body"])
        self.assertEqual("identity", kwargs["headers"]["Accept-Encoding"])
        expected = base64.b64encode(("admin:" + PASSWORD).encode()).decode()
        self.assertEqual(
            "Basic " + expected, kwargs["headers"]["Authorization"]
        )
        self.connection.finish.assert_called_once()
        self.assertEqual(1, self.response.close_count)

    def test_query_probes_only_accept_fixed_username(self):
        self.assertEqual(
            (200, {"ok": True}),
            self.request(
                username=QUERY_USER,
                password="b" * 64,
            ),
        )
        for kwargs in (
            {"username": "admin", "password": PASSWORD},
            {"username": "other", "password": PASSWORD},
            {"username": "depositar_filtered", "password": PASSWORD},
            {"username": QUERY_USER},
            {"password": PASSWORD},
            {"username": QUERY_USER, "password": True},
        ):
            with (
                self.subTest(kwargs=list(kwargs)),
                self.assertRaisesRegex(
                    ValueError,
                    "credentials_invalid",
                ),
            ):
                self.request(**kwargs)

    def test_query_credentials_allow_search_and_exact_denial_probes(self):
        for method, path, payload, status in (
            ("POST", "/" + INDEX + "/_search", {"size": 0}, 200),
            ("GET", "/" + INDEX + "/_mapping", None, 403),
            ("PUT", "/" + INDEX + "/_mapping", {"properties": {}}, 403),
            (
                "PUT",
                "/" + INDEX + "/_doc/authorization-probe",
                {"authorization_probe": True},
                403,
            ),
            ("POST", transport.OFF_INDEX, {"size": 0}, 403),
            ("GET", transport.SECURITY + "internalusers", None, 403),
        ):
            with self.subTest(method=method, path=path):
                self.response = Response(status=status)
                expected = (
                    (200, {"ok": True}) if status == 200 else (403, None)
                )
                self.assertEqual(
                    expected,
                    self.client.request(
                        method,
                        path,
                        payload,
                        username=QUERY_USER,
                        password="b" * 64,
                    ),
                )
                self.assertEqual(1, self.response.close_count)

    def test_query_credentials_reject_operator_operations_before_connect(self):
        for method, path, payload, ndjson in (
            ("POST", "/" + INDEX + "/_bulk", "{}\n", True),
            ("GET", "/" + INDEX + "/_stats/store", None, False),
            ("POST", "/" + INDEX + "/_refresh", None, False),
            (
                "GET",
                transport.SECURITY + "roles/" + QUERY_USER,
                None,
                False,
            ),
            (
                "PUT",
                transport.SECURITY + "roles/" + QUERY_USER,
                {"index_permissions": []},
                False,
            ),
            (
                "PUT",
                transport.SECURITY + "internalusers/" + QUERY_USER,
                {"password": "b" * 64},
                False,
            ),
            (
                "PUT",
                transport.SECURITY + "rolesmapping/" + QUERY_USER,
                {"users": []},
                False,
            ),
        ):
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(
                    transport.TransportError, "credentials_operation_invalid"
                ),
            ):
                self.client.request(
                    method,
                    path,
                    payload,
                    username=QUERY_USER,
                    password="b" * 64,
                    ndjson=ndjson,
                )
        self.factory.assert_not_called()

    def test_admin_credentials_cannot_issue_query_denial_probes(self):
        for method, path, payload in (
            ("GET", transport.SECURITY + "internalusers", None),
            ("POST", transport.OFF_INDEX, {"size": 0}),
            (
                "PUT",
                "/" + INDEX + "/_doc/authorization-probe",
                {"authorization_probe": True},
            ),
        ):
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(
                    transport.TransportError, "credentials_operation_invalid"
                ),
            ):
                self.client.request(method, path, payload)
        self.factory.assert_not_called()

    def test_peer_and_budget_fail_before_tls(self):
        self.context.load_verify_locations.reset_mock()
        for peer in (
            "127.0.0.1",
            "192.0.2.20",
            "::1",
            "172.030.0.2",
            "host",
            None,
        ):
            with self.subTest(peer=peer), self.assertRaises(ValueError):
                transport.OpenSearchClient(peer, b"CA", PASSWORD)
        for budget in (True, 0, -1, 601, float("nan"), "20"):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                transport.OpenSearchClient(
                    PEER, b"CA", PASSWORD, budget_seconds=budget
                )
        self.context.load_verify_locations.assert_not_called()

    def test_invalid_operations_never_open_connection(self):
        for method, path in (
            ("GET", "/_stats/store"),
            ("POST", "/" + INDEX + "/_stats/store"),
            ("GET", "https://evil.example/_mapping"),
            ("DELETE", "/" + INDEX),
            ("POST", "/" + INDEX + "/_search?pretty"),
            ("POST", "/" + INDEX + "/_search#fragment"),
            ("GET", "/_cluster/settings"),
            ("POST", "/_bulk"),
            ("PUT", "/" + INDEX + "/_doc/arbitrary"),
            ("GET", transport.SECURITY + "internalusers/other"),
            ("DELETE", transport.SECURITY + "internalusers/other"),
            ("DELETE", transport.SECURITY + "internalusers"),
        ):
            with (
                self.subTest(method=method, path=path),
                self.assertRaisesRegex(
                    ValueError,
                    "operation_invalid",
                ),
            ):
                self.client.request(method, path)
        self.factory.assert_not_called()

    def test_the_user_of_an_old_installation_can_only_be_deleted(self):
        for path in transport.OLD_USER_PATHS:
            with self.subTest(path=path):
                for method in ("GET", "PUT"):
                    with self.assertRaisesRegex(
                        ValueError, "operation_invalid"
                    ):
                        self.client.request(method, path)
                self.response = Response()
                self.assertEqual(
                    (200, {"ok": True}), self.client.request("DELETE", path)
                )

    def test_only_admin_can_delete_the_three_fixed_query_resources(self):
        for kind in ("rolesmapping", "internalusers", "roles"):
            path = transport.SECURITY + kind + "/" + QUERY_USER
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(
                    ValueError, "credentials_operation_invalid"
                ):
                    self.client.request(
                        "DELETE",
                        path,
                        username=QUERY_USER,
                        password=PASSWORD,
                    )
                with self.assertRaisesRegex(ValueError, "payload_invalid"):
                    self.client.request("DELETE", path, {})
                self.response = Response()
                self.assertEqual(
                    (200, {"ok": True}), self.client.request("DELETE", path)
                )

    def test_bounded_response_classifies_declared_and_streamed_overflow(self):
        for declared in ("33", None):
            with self.subTest(declared=declared):
                self.response = Response(
                    b"private response" * 3,
                    headers={"Content-Length": declared},
                )
                with (
                    patch.object(transport, "MAX_RESPONSE_BYTES", 32),
                    self.assertRaisesRegex(
                        transport.TransportError,
                        "^catalog_transport_request_failed$",
                    ) as caught,
                ):
                    self.request()
                self.assertEqual("too_large", caught.exception.transport)

    def test_socket_errors_keep_only_the_fixed_classification(self):
        for error, kind in (
            (TimeoutError("private upstream"), "timeout"),
            (ConnectionRefusedError("private upstream"), "refused"),
            (ConnectionResetError("private upstream"), "reset"),
        ):
            with self.subTest(kind=kind):
                self.connection.request.side_effect = error
                with self.assertRaisesRegex(
                    transport.TransportError,
                    "^catalog_transport_request_failed$",
                ) as caught:
                    self.request()
                self.assertEqual(kind, caught.exception.transport)

    def test_ndjson_only_for_physical_bulk(self):
        self.assertEqual(
            (200, {"ok": True}),
            self.client.request(
                "POST",
                "/" + INDEX + "/_bulk",
                '{"update":{}}\n',
                ndjson=True,
            ),
        )
        self.assertEqual(
            "application/x-ndjson",
            self.connection.request.call_args.kwargs["headers"][
                "Content-Type"
            ],
        )
        for method, path, payload, ndjson in (
            ("POST", "/" + INDEX + "/_bulk", {}, False),
            ("POST", "/" + INDEX + "/_bulk", "{}", True),
            ("POST", "/" + INDEX + "/_search", "{}\n", True),
            ("GET", "/" + INDEX + "/_mapping", {}, False),
            ("POST", "/" + INDEX + "/_search", [], False),
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.client.request(method, path, payload, ndjson=ndjson)

    def test_denial_body_is_never_returned(self):
        for status in (401, 403, 404, 500):
            self.response = Response(b"private diagnostic", status=status)
            with self.subTest(status=status):
                self.assertEqual((status, None), self.request())

    def test_non_success_responses_still_enforce_stream_and_length_bounds(
        self,
    ):
        timers = []
        real_timer = transport.threading.Timer

        def start_timer(*arguments, **keywords):
            timer = real_timer(*arguments, **keywords)
            timers.append(timer)
            return timer

        for status in (403, 500):
            for headers, limit in (
                ({"Content-Length": None}, 16),
                ({"Content-Length": "1"}, 1024),
            ):
                self.response = Response(
                    b"PRIVATE response diagnostic",
                    status=status,
                    headers=headers,
                )
                self.response.read1 = Mock(wraps=self.response.read1)
                self.connection.finish.reset_mock()
                timers.clear()
                with (
                    self.subTest(status=status, headers=headers),
                    patch.object(transport, "MAX_RESPONSE_BYTES", limit),
                    patch.object(
                        transport.threading, "Timer", side_effect=start_timer
                    ),
                    self.assertRaisesRegex(
                        transport.TransportError,
                        "^catalog_transport_request_failed$",
                    ) as caught,
                ):
                    self.request()
                self.assertGreater(self.response.read1.call_count, 0)
                self.assertTrue(self.response.closed)
                self.assertEqual(1, self.response.close_count)
                self.connection.finish.assert_called_once_with()
                self.assertEqual(1, len(timers))
                self.assertFalse(timers[0].is_alive())
                self.assertNotIn("PRIVATE", str(caught.exception))

    def test_invalid_ndjson_bytes_fail_before_connection_and_watchdog(self):
        multibyte = "雨\n"
        self.assertEqual(2, len(multibyte))
        self.assertEqual(4, len(multibyte.encode("utf-8")))
        for payload, limit in (("\ud800\n", 4), (multibyte, 3)):
            with (
                self.subTest(payload=payload),
                patch.object(transport, "MAX_REQUEST_BYTES", limit),
                patch.object(transport.threading, "Timer") as timer,
                self.assertRaisesRegex(
                    transport.TransportError,
                    "^catalog_transport_payload_invalid$",
                ),
            ):
                self.client.request(
                    "POST", "/" + INDEX + "/_bulk", payload, ndjson=True
                )
            self.assertLessEqual(len(payload), limit)
            self.factory.assert_not_called()
            timer.assert_not_called()

    def test_redirect_encoding_length_content_type_and_schema_rejected(self):
        for response in (
            Response(status=302),
            Response(headers={"Content-Encoding": "gzip"}),
            Response(headers={"Content-Length": "-1"}),
            Response(headers={"Content-Length": "100000000"}),
            Response(headers={"Content-Length": "1"}),
            Response(headers={"Content-Length": "24"}),
            Response(headers={"Content-Type": "text/html"}),
            Response(b"[]"),
            Response(b'{"key":1,"key":2}'),
            Response(b'{"key":NaN}'),
            Response(b"not JSON"),
        ):
            self.response = response
            with (
                self.subTest(status=response.status),
                self.assertRaisesRegex(
                    ValueError,
                    "request_failed",
                ),
            ):
                self.request()
            self.assertEqual(1, response.close_count)
        self.assertEqual(11, self.connection.finish.call_count)

    def test_output_and_request_caps_even_without_length(self):
        self.response = Response(b" " * 50)
        self.response.headers.pop("Content-Length")
        with (
            patch.object(transport, "MAX_RESPONSE_BYTES", 20),
            self.assertRaises(ValueError),
        ):
            self.request()
        with (
            patch.object(transport, "MAX_REQUEST_BYTES", 1),
            self.assertRaisesRegex(
                ValueError,
                "payload_invalid",
            ),
        ):
            self.request()

    def test_failed_network_is_closed_without_echoing_error(self):
        self.connection.request.side_effect = OSError("private diagnostic")
        with self.assertRaisesRegex(
            ValueError, "catalog_transport_request_failed$"
        ):
            self.request()
        self.connection.finish.assert_called_once()

    def request_failure(self):
        return self.assertRaisesRegex(
            transport.TransportError, "catalog_transport_request_failed$"
        )

    def assert_closed_once(self):
        self.connection.finish.assert_called_once()
        self.assertEqual(1, self.response.close_count)

    def test_deep_response_json_has_only_fixed_error_code(self):
        self.response = Response(
            b'{"private":"must-not-echo","nested":'
            + b"[" * 2048
            + b"0"
            + b"]" * 2048
            + b"}"
        )
        with self.request_failure():
            self.request()
        self.assert_closed_once()

    def test_depth_limit_does_not_depend_on_json_decoder_recursion_limit(self):
        value = {}
        for _ in range(transport.MAX_JSON_DEPTH):
            value = {"nested": [value]}
        with (
            patch.object(transport, "strict_json", return_value=value),
            self.request_failure(),
        ):
            self.request()
        self.assert_closed_once()

    def test_depth_boundary_accepts_reviewed_nested_response(self):
        with patch.object(transport, "MAX_JSON_DEPTH", 3):
            transport._response_depth({"nested": [{"vector": 1.0}]})
            with self.assertRaises(transport.TransportError):
                transport._response_depth({"nested": [{"vector": [1.0]}]})

    def assert_rejected_before_decoding(self, raw: bytes):
        self.response = Response(raw)
        with (
            patch.object(transport, "strict_json") as decoder,
            self.request_failure(),
        ):
            self.request()
        decoder.assert_not_called()
        self.connection.finish.assert_called_once()

    def test_giant_numeric_token_fails_before_python39_integer_decoding(self):
        self.assert_rejected_before_decoding(
            b'{"number":' + b"1" * 100000 + b"}"
        )
        self.assertEqual(1, self.response.close_count)

    def test_deep_wire_json_fails_before_decoder_recursion(self):
        self.assert_rejected_before_decoding(
            b'{"value":' + b"[" * 64 + b"0" + b"]" * 64 + b"}"
        )

    def test_vector_floats_escaped_text_and_long_quoted_digits_are_valid(self):
        value = {
            "vectors": [1.23456789012345, -2.220446049e-20, 1.25e-8, 0.0]
            * 192,
            "text": '\\"[{' + "1" * 100000,
            "integer_boundary": int("1" * 64),
        }
        self.response = Response(json.dumps(value).encode())
        self.assertEqual((200, value), self.request())
        self.assert_closed_once()

    def test_exponent_overflow_cannot_enter_a_successful_response(self):
        for raw in (
            b'{"value":1e999}',
            b'{"vectors":[' + b"0.25," * 767 + b"1e999]}",
        ):
            self.response = Response(raw)
            with (
                self.subTest(size=len(raw)),
                self.request_failure(),
            ):
                self.request()
            self.assertEqual(1, self.response.close_count)
        self.assertEqual(2, self.connection.finish.call_count)

    def test_response_parser_overflow_is_sanitized_and_closed(self):
        with (
            patch.object(
                transport,
                "strict_json",
                side_effect=OverflowError("private diagnostic"),
            ),
            self.request_failure(),
        ):
            self.request()
        self.assert_closed_once()

    def test_parser_finishing_after_watchdog_cannot_return_success(self):
        # The clock stands still, so only the watchdog can end this request.
        client = transport.OpenSearchClient(
            PEER, b"synthetic CA", PASSWORD, clock=lambda: 0, budget_seconds=5
        )

        def parse_until_watchdog_fires(_data):
            watchdog.return_value.start.assert_called_once_with()
            seconds, expire = watchdog.call_args.args
            self.assertEqual(5, seconds)
            expire()
            return {"ok": True}

        with (
            patch.object(transport.threading, "Timer") as watchdog,
            patch.object(
                transport,
                "strict_json",
                side_effect=parse_until_watchdog_fires,
            ),
            self.request_failure() as failure,
        ):
            client.request("POST", "/" + INDEX + "/_search", {})
        self.assertEqual("timeout", transport.failure_kind(failure.exception))
        self.connection.abort.assert_called_once()
        self.assert_closed_once()

    def test_expired_or_backwards_clock_never_opens_connection(self):
        for clock in (iter((0, 600)).__next__, iter((1, 0)).__next__):
            client = transport.OpenSearchClient(
                PEER, b"CA", PASSWORD, clock=clock
            )
            with self.assertRaisesRegex(
                transport.TransportError,
                "catalog_transport_deadline_exceeded$",
            ) as failure:
                client.request("POST", "/" + INDEX + "/_search", {})
            self.assertEqual(
                "timeout", transport.failure_kind(failure.exception)
            )
        self.factory.assert_not_called()

    def test_parent_deadline_limits_initial_socket_timeout_and_later_requests(
        self,
    ):
        tick = [100.0]
        client = transport.OpenSearchClient(
            PEER, b"CA", PASSWORD, clock=lambda: tick[0], deadline=101.0
        )
        self.assertEqual(
            (200, {"ok": True}),
            client.request("POST", "/" + INDEX + "/_search", {}),
        )
        self.assertEqual(1, self.factory.call_args.kwargs["timeout"])
        tick[0] = 101.0
        with self.assertRaisesRegex(ValueError, "deadline_exceeded"):
            client.request("POST", "/" + INDEX + "/_search", {})
        self.factory.assert_called_once()

    def test_total_budget_includes_body_reading(self):
        ticks = iter((0, 0, 0, 599, 600))
        client = transport.OpenSearchClient(
            PEER, b"CA", PASSWORD, clock=ticks.__next__
        )
        with self.assertRaisesRegex(ValueError, "request_failed"):
            client.request("POST", "/" + INDEX + "/_search", {})
        self.connection.finish.assert_called_once()

    def test_total_budget_includes_parsing(self):
        tick = [0]
        client = transport.OpenSearchClient(
            PEER, b"CA", PASSWORD, clock=lambda: tick[0]
        )

        def parse_until_budget_ends(_data):
            tick[0] = 600
            return {"ok": True}

        with (
            patch.object(
                transport, "strict_json", side_effect=parse_until_budget_ends
            ),
            self.assertRaisesRegex(ValueError, "request_failed"),
        ):
            client.request("POST", "/" + INDEX + "/_search", {})
        self.connection.finish.assert_called_once()

    def test_connection_uses_pinned_ip_and_fixed_sni(self):
        # Stop the constructor mock temporarily to exercise real connect code.
        self.factory_patch.stop()
        raw, context = Mock(), Mock()
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        with patch.object(
            transport.socket, "create_connection", return_value=raw
        ) as connect:
            connection = transport._PinnedHTTPSConnection(
                PEER, context=context, timeout=3
            )
            connection.connect()
        connect.assert_called_once_with((PEER, 9200), 3)
        context.wrap_socket.assert_called_once_with(
            raw,
            server_hostname="opensearch-search",
            do_handshake_on_connect=False,
        )
        context.wrap_socket.return_value.do_handshake.assert_called_once_with()


@unittest.skipUnless(
    shutil.which("openssl"), "loopback TLS fixture requires OpenSSL"
)
class RealTLSContracts(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-operator-tls-"
        )
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        key, certificate = root / "key.pem", root / "ca.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(certificate),
                "-days",
                "1",
                "-subj",
                "/CN=opensearch-search",
                "-addext",
                "subjectAltName=DNS:opensearch-search",
            ],
            check=True,
            capture_output=True,
            timeout=15,
            umask=0o077,
        )
        self.ca = certificate.read_bytes()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(certificate), str(key))
        self.server.socket = context.wrap_socket(
            self.server.socket, server_side=True
        )
        thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        original_connect = socket.create_connection

        def loopback_only(address, timeout):
            self.assertEqual((PEER, 9200), address)
            return original_connect(self.server.server_address, timeout)

        mocked = patch.object(
            transport.socket, "create_connection", side_effect=loopback_only
        )
        mocked.start()
        self.addCleanup(mocked.stop)

    def test_real_tls_hostname_verified_with_connection_close(self):
        client = transport.OpenSearchClient(PEER, self.ca, PASSWORD)
        self.assertEqual(
            (200, {"ok": True}),
            client.request(
                "POST",
                "/" + INDEX + "/_search",
                {},
            ),
        )

    def test_real_tls_wrong_hostname_is_not_bypassed_by_ip(self):
        client = transport.OpenSearchClient(PEER, self.ca, PASSWORD)
        with (
            patch.object(transport, "HOST", "wrong-host"),
            self.assertRaisesRegex(
                ValueError,
                "catalog_transport_request_failed$",
            ),
        ):
            client.request("POST", "/" + INDEX + "/_search", {})

    @unittest.skipUnless(
        hasattr(ssl.SSLSocket, "get_unverified_chain"), "requires Python 3.13"
    )
    def test_peer_certificates_require_a_verified_handshake(self):
        client = transport.OpenSearchClient(PEER, self.ca, PASSWORD)
        self.assertEqual(
            [ssl.PEM_cert_to_DER_cert(self.ca.decode("ascii"))],
            client.peer_certificates(),
        )
        with (
            patch.object(transport, "HOST", "wrong-host"),
            self.assertRaisesRegex(
                ValueError, "catalog_transport_request_failed$"
            ),
        ):
            client.peer_certificates()

    def assert_slow_framing_obeys_deadline(self, prefix, suffix):
        stopped, sent = threading.Event(), threading.Event()

        def slow_response(handler):
            handler.rfile.read(int(handler.headers.get("Content-Length", "0")))
            try:
                handler.connection.sendall(prefix)
                # Each byte arrives faster than the socket inactivity timeout.
                # The complete frame takes 3.2 seconds without an absolute
                # stop.
                for byte in b"x" * 160:
                    if stopped.wait(0.02):
                        return
                    handler.connection.sendall(bytes((byte,)))
                handler.connection.sendall(suffix)
                sent.set()
            except OSError:
                # The watchdog's expected shutdown must not print handler
                # errors.
                pass

        with patch.object(
            self.server.RequestHandlerClass, "do_POST", slow_response
        ):
            started = time.monotonic()
            client = transport.OpenSearchClient(
                PEER, self.ca, PASSWORD, budget_seconds=1
            )
            try:
                with self.assertRaisesRegex(
                    transport.TransportError,
                    "catalog_transport_request_failed$",
                ):
                    client.request("POST", "/" + INDEX + "/_search", {})
                self.assertFalse(sent.is_set())
                self.assertGreaterEqual(time.monotonic() - started, 0.8)
            finally:
                stopped.set()

    def test_slow_drip_response_header_cannot_extend_total_deadline(self):
        self.assert_slow_framing_obeys_deadline(
            b"HTTP/1.1 200 OK\r\nX-Slow: ",
            b"\r\nContent-Type: application/json\r\nContent-Length: 2\r\n"
            b"Connection: close\r\n\r\n{}",
        )

    def test_slow_drip_chunk_size_line_cannot_extend_total_deadline(self):
        self.assert_slow_framing_obeys_deadline(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n2;",
            b"\r\n{}\r\n0\r\n\r\n",
        )

    def test_invalid_ca_is_rejected_before_connect(self):
        with self.assertRaisesRegex(ValueError, "ca_invalid"):
            transport.OpenSearchClient(PEER, b"not a certificate", PASSWORD)


if __name__ == "__main__":
    unittest.main()
