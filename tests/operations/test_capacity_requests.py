"""The capacity script asks a site over HTTP and follows no redirect."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

from depositarai.operations import capacity

TOKEN = "secret-session-token"
COOKIE = "private-cookie-value"


class LocalHandler(BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, dict[str, str], bytes]]] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.seen.append(
            (
                self.path,
                {name.lower(): value for name, value in self.headers.items()},
                self.rfile.read(length),
            )
        )
        if self.path == "/api/turn":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.end_headers()
            return
        body = b'{"error":{"code":"busy"}}'
        self.send_response(429)
        self.send_header("Retry-After", "4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class SiteTests(unittest.TestCase):
    def test_local_http_headers_errors_and_no_redirects(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LocalHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        site = capacity.Site(origin, cookie=COOKIE)
        LocalHandler.seen.clear()
        status, retry, raw = site("POST", "/api/session", {}, TOKEN)
        self.assertEqual((429, "4"), (status, retry))
        self.assertEqual("busy", json.loads(raw)["error"]["code"])
        path, headers, body = LocalHandler.seen[0]
        self.assertEqual("/api/session", path)
        self.assertEqual(origin, headers["origin"])
        self.assertEqual("Bearer " + TOKEN, headers["authorization"])
        self.assertEqual(COOKIE, headers["cookie"])
        self.assertEqual("application/json", headers["content-type"])
        self.assertEqual(b"{}", body)
        status, _, _ = site("POST", "/api/turn", {"version": 0})
        self.assertEqual(302, status)
        self.assertEqual(2, len(LocalHandler.seen))
