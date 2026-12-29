"""Record requests forwarded to the disposable public-entry gateway."""

import json
import ssl
from http.server import BaseHTTPRequestHandler, HTTPServer

calls = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def handle_request(self):
        body = self.rfile.read(
            int(self.headers.get("Content-Length", "0"))
        ).decode()
        if self.path != "/stats":
            calls.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "body": body,
                    "client_ip": self.headers.get("X-Real-IP"),
                    "forwarded_host": self.headers.get("X-Forwarded-Host"),
                    "unlisted_headers": any(
                        (
                            name.lower()
                            in {
                                "forwarded",
                                "x-forwarded-for",
                                "x-forwarded-uri",
                                "x-anubis-status",
                                "x-depositar-subject",
                                "x-unused-fixture",
                            }
                            for name in self.headers
                        )
                    ),
                    "has_bearer": self.headers.get("Authorization")
                    == "Bearer fixture-session",
                    "has_guest": "__Host-fixture-guest=guest"
                    in self.headers.get("Cookie", ""),
                }
            )
        raw = json.dumps({"calls": calls}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_DELETE = handle_request


if __name__ == "__main__":
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(
        "/fixture/tls/public-entry.pem", "/fixture/tls/public-entry.key"
    )
    context.load_verify_locations("/fixture/tls/ca.pem")
    context.verify_mode = ssl.CERT_REQUIRED
    server = HTTPServer(("0.0.0.0", 9443), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
