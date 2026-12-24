"""Run a real HTTP server on the loopback address for one test."""

import ssl
import subprocess
import threading
from http.server import ThreadingHTTPServer


def serve_loopback(handler, *, tls=None):
    """Start the daemon server; return it with its stop-and-join cleanup."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    if tls is not None:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(
        target=lambda: server.serve_forever(poll_interval=0.01),
        daemon=True,
    )
    thread.start()

    def cleanup():
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)

    return server, cleanup


def loopback_certificate(folder):
    """Write a certificate for the loopback address. Return it and its TLS."""
    key, certificate = folder / "key.pem", folder / "certificate.pem"
    options = "req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=loopback"
    subprocess.run(
        ["openssl", *options.split()]
        + ["-addext", "subjectAltName=IP:127.0.0.1"]
        + ["-keyout", str(key), "-out", str(certificate)],
        check=True,
        capture_output=True,
        timeout=15,
    )
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(certificate, key)
    return certificate, tls
