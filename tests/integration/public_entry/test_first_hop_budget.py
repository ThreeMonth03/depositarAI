"""Check the front proxy connection budget for incoming HTTPS requests."""

import json
import os
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from hashlib import sha256
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

import pytest

from depositarai.operations.deployment import proxy_tls_config as edge
from tests.integration.network_fixture import retry_networks
from tests.integration.public_entry.entry_fixture import reserve_port
from tests.support.public_entry_images import front_proxy_service

pytestmark = pytest.mark.docker(job="entry-gateway")


NAME = "public.example.test"
PEER = "127.0.0.1"
OTHER_PEER = "127.0.0.2"
UPSTREAM_REQUEST_ID = "e" * 32
INVALID_UPSTREAM_REQUEST_IDS = {
    "/request-id/malformed": "g" * 32,
    "/request-id/overlong": "a" * 33,
    "/request-id/control": "b" * 31 + "\x01",
    "/request-id/uppercase": "C" * 32,
}
ROOT = edge.ASSETS.parents[1]


def render_first_hop(port, entry_port):
    return edge.render_proxy(
        ("native", Path(__file__).with_name("first-hop.conf.template")),
        (NAME, f"{NAME}:{port}", port),
        "$proxy_protocol_addr",
        f"{PEER}:{port}",
        edge.ConnectionBudget(),
        ENTRY=f"{PEER}:{entry_port}",
        hsts=True,
        proxy_request_id="$request_id",
    )


class SearchFixture(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        request_id = INVALID_UPSTREAM_REQUEST_IDS.get(
            self.path, UPSTREAM_REQUEST_ID
        )
        if self.path == "/request-id/echo":
            request_id = self.headers["X-Request-ID"]
        self.reply(
            {"status": "ok", "peer": self.headers["X-Real-IP"]},
            request_id=request_id,
        )

    def do_POST(self):
        query = json.loads(
            self.rfile.read(int(self.headers["Content-Length"]))
        )
        self.server.search_started.set()
        time.sleep(30)
        self.reply({"query": query["query"], "version": 1})

    def reply(self, result, *, request_id=UPSTREAM_REQUEST_ID):
        header_value = request_id.replace("\r", "").replace("\n", "")
        if header_value != request_id:
            raise ValueError("invalid fixture request ID header")
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-ID", header_value)
        self.end_headers()
        self.wfile.write(body)


class NativeClient(HTTPSConnection):
    def connect(self):
        raw = socket.create_connection(
            (self.host, self.port), self.timeout, self.source_address
        )
        with raw:
            self.sock = self._context.wrap_socket(raw, server_hostname=NAME)


class NativeFirstHopBudgetTests(unittest.TestCase):
    @classmethod
    @retry_networks
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="native-https-fixture-")
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        cls.start_upstream()
        cls.start_edge(root)

    @classmethod
    def start_upstream(cls):
        upstream = ThreadingHTTPServer((PEER, 0), SearchFixture)
        cls.search_started = upstream.search_started = Event()
        cls.entry_port = upstream.server_port
        worker = Thread(target=upstream.serve_forever)
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(upstream.server_close)
        cls.addClassCleanup(upstream.shutdown)

    @classmethod
    def start_edge(cls, root):
        certs = root / "certs"
        subprocess.run(
            [
                "bash",
                ROOT / "tests/support/generate-edge-tls-test-certs.sh",
                certs,
                NAME,
                "origin.example.test",
            ],
            capture_output=True,
            check=True,
            timeout=20,
        )
        cls.directory = directory = certs / "vm"
        context = certs / "probe/office-ca.crt"
        cls.context = ssl.create_default_context(cafile=context)
        config = directory / "nginx.conf"
        config.touch(mode=0o600)
        listener = cls.enterClassContext(reserve_port())
        cls.port = listener.getsockname()[1]
        cls.authority = f"{NAME}:{cls.port}"
        rendered = render_first_hop(cls.port, cls.entry_port)
        config.write_bytes(rendered)
        project = "depositar-native-https-test-" + uuid4().hex[:12]
        cls.compose = [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "--project-name",
            project,
            "--file",
            Path(__file__).with_name("native-tls.compose.json"),
        ]
        cls.environment = {
            **os.environ,
            "EDGE_TLS_UID": str(os.geteuid()),
            "EDGE_TLS_GID": str(os.getegid()),
            "NATIVE_TLS_DIR": str(directory),
            "NATIVE_TLS_ABUSE_SCRIPT": str(edge.ASSETS / edge.ABUSE_SCRIPT),
            "NATIVE_TLS_CONFIG_SHA256": sha256(rendered).hexdigest(),
            "NATIVE_TLS_IMAGE": front_proxy_service()["image"],
        }
        cls.addClassCleanup(cls.command, "down", "--timeout", "2")
        listener.close()
        try:
            cls.command("up", "--wait", "--pull", "never")
        except AssertionError as error:
            logs = cls.command("logs", "--tail", "10", "edge")
            raise AssertionError(f"{error}\n{logs}") from None
        cls.await_ready()

    @classmethod
    def command(cls, *args):
        result = subprocess.run(
            [*cls.compose, *args],
            env=cls.environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if result.returncode:
            raise AssertionError(result.stderr)
        return result.stdout

    @classmethod
    def await_ready(cls):
        for _ in range(30):
            try:
                status, _ = cls.request(PEER)
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.1)
        raise AssertionError(cls.command("logs", "--tail", "10", "edge"))

    @classmethod
    def client(cls, source, *, timeout=8):
        return NativeClient(
            PEER,
            cls.port,
            timeout=timeout,
            source_address=(source, 0),
            context=cls.context,
        )

    @classmethod
    def request(cls, source, *, body=None, headers=None):
        with closing(cls.client(source, timeout=40)) as connection:
            connection.request(
                "POST" if body is not None else "GET",
                "/api/turn" if body is not None else "/healthz",
                body=body,
                headers={"Host": cls.authority, **(headers or {})},
            )
            with connection.getresponse() as response:
                return response.status, response.read()

    def open_incomplete(self, peers, kind, source):
        if kind == "handshake":
            return peers.enter_context(
                socket.create_connection(
                    (PEER, self.port), timeout=2, source_address=(source, 0)
                )
            )
        client = peers.enter_context(closing(self.client(source)))
        client.connect()
        if kind == "headers":
            client.send(
                f"GET /healthz HTTP/1.1\r\nHost: {self.authority}\r\n".encode()
            )
        else:
            client.send(
                (
                    f"POST /api/turn HTTP/1.1\r\nHost: {self.authority}\r\n"
                    "Content-Type: application/json\r\n"
                    "Content-Length: 16\r\n\r\n{"
                ).encode()
            )
        return client.sock

    def assert_rejected(self, source):
        with (
            closing(self.client(source, timeout=2)) as connection,
            self.assertRaises((ConnectionResetError, ssl.SSLEOFError)),
        ):
            connection.connect()

    def assert_expired(self, transfers, started):
        for peer in transfers:
            peer.settimeout(max(0.05, started + 12 - time.monotonic()))
            try:
                data = peer.recv(4096)
                if data.startswith(b"HTTP/1.1 408 "):
                    data = peer.recv(4096)
            except (ConnectionResetError, ssl.SSLEOFError):
                continue
            self.assertEqual(data, b"")

    def test_each_source_has_its_own_slots_before_http(self):
        for kind in ("handshake", "headers", "body"):
            with self.subTest(kind=kind), ExitStack() as peers:
                started = time.monotonic()
                transfers = [
                    self.open_incomplete(peers, kind, PEER)
                    for _ in range(edge.ConnectionBudget().peer)
                ]
                self.assert_rejected(PEER)
                status, response = self.request(
                    OTHER_PEER,
                    headers={"X-Real-IP": PEER, "X-Forwarded-For": PEER},
                )
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(response)["peer"], OTHER_PEER)
                self.assert_rejected(PEER)
                if kind == "headers":
                    time.sleep(max(0, started + 2.5 - time.monotonic()))
                    transfers[0].sendall(b"X-Fixture: pending\r\n")
                self.assert_expired(transfers, started)
                self.assertEqual(self.request(PEER)[0], 200)

    def test_header_size_preserves_room_for_both_cookies(self):
        cookies = "pass=" + "a" * 3000 + "; guest=" + "b" * 3000
        self.assertEqual(
            self.request(PEER, headers={"Cookie": cookies})[0], 200
        )
        status, _ = self.request(PEER, headers={"X-Fixture": "a" * 8192})
        self.assertEqual(status, 400)

    def test_body_size_limit_is_applied_at_the_edge(self):
        status, _ = self.request(PEER, body=b"x" * 4097)
        self.assertEqual(status, 413)

    def audited_request_id(self, path, *, host=None, status=200, headers=None):
        with closing(self.client(PEER)) as connection:
            connection.request(
                "GET",
                path,
                headers={"Host": host or self.authority, **(headers or {})},
            )
            with connection.getresponse() as response:
                self.assertEqual(response.status, status)
                self.assertEqual(
                    response.getheader("Strict-Transport-Security"),
                    "max-age=86400",
                )
                request_id = response.getheader("X-Request-ID")
                response.read()

        logs = self.command("logs", "--no-log-prefix", "--tail", "1", "edge")
        record = json.loads(logs)
        self.assertEqual(
            (record["status"], record["request_id"]), (status, request_id)
        )
        return request_id

    def test_response_and_log_use_upstream_request_id_when_present(self):
        self.assertEqual(
            self.audited_request_id("/healthz"), UPSTREAM_REQUEST_ID
        )
        local = self.audited_request_id(
            "/healthz", host="other.example.test", status=421
        )
        self.assertRegex(local, r"\A[0-9a-f]{32}\Z")
        self.assertNotEqual(local, UPSTREAM_REQUEST_ID)

    def test_invalid_upstream_request_ids_use_local_id(self):
        for path in INVALID_UPSTREAM_REQUEST_IDS:
            with self.subTest(path=path):
                request_id = self.audited_request_id(path)
                self.assertRegex(request_id, r"\A[0-9a-f]{32}\Z")

    def test_client_request_id_is_replaced_before_proxying(self):
        client_id = "d" * 32
        request_id = self.audited_request_id(
            "/request-id/echo", headers={"X-Request-ID": client_id}
        )
        self.assertRegex(request_id, r"\A[0-9a-f]{32}\Z")
        self.assertNotEqual(request_id, client_id)

    def test_container_refuses_config_changed_after_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            for name in ("server.crt", "server.key"):
                material = path / name
                material.touch(mode=0o600)
                material.write_bytes((self.directory / name).read_bytes())
            config = (self.directory / "nginx.conf").read_bytes()
            directive = (
                f"limit_conn native_total {edge.FIRST_HOP_CONNECTIONS};"
            )
            (path / "nginx.conf").write_bytes(
                config.replace(directive.encode(), b"")
            )
            rejected = subprocess.run(
                [
                    *self.compose,
                    "run",
                    "--rm",
                    "--no-deps",
                    "--pull",
                    "never",
                    "edge",
                ],
                env={**self.environment, "NATIVE_TLS_DIR": directory},
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("edge_tls_connection_budget_invalid", rejected.stderr)

    def test_long_search_completes_while_other_source_remains_usable(self):
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=1) as worker:
            search = worker.submit(
                self.request,
                PEER,
                body='{"query":"climate"}',
                headers={"Content-Type": "application/json"},
            )
            self.assertTrue(self.search_started.wait(timeout=5))
            self.assertFalse(search.done())
            self.assertEqual(self.request(OTHER_PEER)[0], 200)
            status, body = search.result(timeout=38)
        self.assertGreaterEqual(time.monotonic() - started, 30)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"query": "climate", "version": 1})
