"""Check private CA trust and hostname verification on a local TLS server."""

import asyncio
import json
import os
import ssl
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.website_backend.settings import WebSettings
from depositarai.website_backend.upstream import Upstream, UpstreamError
from tests.support.web_support import ORIGIN


class PrivateUpstreamTLSTests(unittest.TestCase):
    """Actual local TLS proves private trust never disables identity
    checking.
    """

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-web-ca-test-"
        )
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)

        def openssl(*args: str | Path):
            subprocess.run(
                ["openssl", *args],
                cwd=cls.root,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                timeout=15,
            )

        for name in ("ca", "wrong-ca"):
            openssl(
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                name + ".key",
                "-out",
                name + ".pem",
                "-days",
                "1",
                "-subj",
                "/CN=isolated-" + name,
                "-addext",
                "basicConstraints=critical,CA:TRUE",
                "-addext",
                "keyUsage=critical,keyCertSign,cRLSign",
            )
        openssl(
            "req",
            "-new",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            "server.key",
            "-out",
            "server.csr",
            "-subj",
            "/CN=127.0.0.1",
        )
        (cls.root / "server.ext").write_text(
            "subjectAltName=IP:127.0.0.1\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
        )
        openssl(
            "x509",
            "-req",
            "-in",
            "server.csr",
            "-CA",
            "ca.pem",
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-out",
            "server.pem",
            "-days",
            "1",
            "-extfile",
            "server.ext",
        )
        cls.key_file = cls.root / "api-key"
        cls.key_file.write_text("1" * 64 + "\n")
        cls.key_file.chmod(0o600)
        cls.requests = []
        body = json.dumps(
            TurnResponse(
                status="rejected",
                message="isolated TLS fixture",
                state=SearchState(),
                revision="a" * 40,
            ).model_dump()
        ).encode()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any):
                pass

            def do_POST(self):
                cls.requests.append(
                    (self.path, self.headers.get("Authorization"))
                )
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(cls.server.server_close)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(
            cls.root / "server.pem", cls.root / "server.key"
        )
        cls.server.socket = context.wrap_socket(
            cls.server.socket, server_side=True
        )
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.settings = WebSettings(
            ORIGIN,
            f"https://127.0.0.1:{cls.server.server_port}",
            cls.key_file,
            upstream_ca_file=cls.root / "ca.pem",
        )

    def setUp(self):
        self.requests.clear()

    def test_private_ca_allows_tls_turn_without_environment_proxy_or_ca(self):
        with patch.dict(
            os.environ,
            {
                "HTTPS_PROXY": "http://127.0.0.1:1",
                "SSL_CERT_FILE": str(self.root / "wrong-ca.pem"),
            },
        ):
            result = asyncio.run(
                Upstream(self.settings).turn({"query": "氣候"})
            )
        self.assertEqual(result.status, "rejected")
        self.assertEqual(self.requests, [("/v1/turn", "Bearer " + "1" * 64)])

    def test_missing_or_wrong_ca_rejects_tls_before_sending_service_key(self):
        for ca in (None, self.root / "wrong-ca.pem"):
            with (
                self.subTest(ca=ca),
                patch.dict(
                    os.environ, {"SSL_CERT_FILE": str(self.root / "ca.pem")}
                ),
                self.assertRaises(UpstreamError),
            ):
                asyncio.run(
                    Upstream(replace(self.settings, upstream_ca_file=ca)).turn(
                        {"query": "氣候"}
                    )
                )
            self.assertEqual(self.requests, [])

    def test_private_ca_does_not_disable_hostname_verification(self):
        settings = replace(
            self.settings,
            upstream=f"https://localhost:{self.server.server_port}",
        )
        with self.assertRaises(UpstreamError):
            asyncio.run(Upstream(settings).turn({"query": "氣候"}))
        self.assertEqual(self.requests, [])

    def test_missing_or_invalid_ca_fails_before_serving(self):
        invalid = self.root / "invalid.pem"
        invalid.write_text("not a CA certificate")
        for ca in (self.root / "missing.pem", invalid, self.root):
            with self.subTest(ca=ca), self.assertRaises(OSError):
                Upstream(replace(self.settings, upstream_ca_file=ca))
        self.assertEqual(self.requests, [])
