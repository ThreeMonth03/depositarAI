"""Check the forwarded header set on requests to the isolated Anubis."""

from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re


PROBE_LANGUAGE = "zh-TW,zh;q=0.9,en;q=0.8"
ALLOWED = {
    "accept",
    "accept-encoding",
    "accept-language",
    "content-length",
    "cookie",
    "host",
    "origin",
    "user-agent",
    "x-forwarded-host",
    "x-forwarded-port",
    "x-forwarded-proto",
    "x-forwarded-uri",
    "x-real-ip",
    "x-request-id",
}


class Observer(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        probe = self.headers.get("Accept-Language") == PROBE_LANGUAGE
        if probe and not self.valid_headers():
            self.send_error(400, "unexpected Anubis headers")
            return
        with closing(HTTPConnection("antibot", 8923, timeout=5)) as connection:
            connection.request("GET", self.path, headers=dict(self.headers))
            with connection.getresponse() as upstream:
                payload = upstream.read()
                self.send_response_only(upstream.status)
                for name, value in upstream.getheaders():
                    if name.lower() not in {
                        "connection",
                        "content-length",
                        "transfer-encoding",
                    }:
                        self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        if probe:
            self.send_header("X-Fixture-Anubis-Headers", "checked")
            self.send_header(
                "X-Fixture-Anubis-Request-ID", self.headers["X-Request-ID"]
            )
        self.end_headers()
        self.wfile.write(payload)

    def valid_headers(self):
        ids = self.headers.get_all("X-Request-ID", [])
        return (
            {name.lower() for name in self.headers} <= ALLOWED
            and len(ids) == 1
            and re.fullmatch(r"[0-9a-f]{32}", ids[0]) is not None
            and self.headers.get("X-Forwarded-Host") == "public.test:9443"
            and self.headers.get("X-Forwarded-Proto") == "https"
            and self.headers.get("X-Forwarded-Port") == "9443"
            and self.headers.get("X-Real-IP") not in (None, "192.0.2.1")
        )


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8924), Observer).serve_forever()
