"""Check listener admission on isolated fixture connections."""

from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection
import errno
from pathlib import Path
import socket
import ssl
import sys


def _transport_denial(error):
    return isinstance(error, (TimeoutError, ssl.SSLError)) or error.errno in {
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.EHOSTUNREACH,
        errno.ENETUNREACH,
    }


def closed(address, port):
    try:
        with socket.create_connection((address, port), timeout=3):
            raise AssertionError(f"unexpected listener on port {port}")
    except OSError as error:
        assert _transport_denial(error), error


def denied(address, port, authority, key, ca=None, peer=None, *, exact=False):
    connector = HTTPConnection
    options = {}
    if ca is not None:
        connector = HTTPSConnection
        context = ssl.create_default_context(cafile=ca)
        context.check_hostname = False
        if peer is not None:
            context.load_cert_chain(
                peer.with_suffix(".pem"), peer.with_suffix(".key")
            )
        options["context"] = context
    headers = {
        "Host": authority,
        "Origin": "https://" + authority,
        "X-Depositar-Edge-Key": key,
        "X-Depositar-Challenge": "fixture.untrusted",
    }
    for path in ("/api/access", "/api/session"):
        with closing(
            connector(address, port, timeout=3, **options)
        ) as connection:
            try:
                connection.request("GET", path, headers=headers)
                response = connection.getresponse()
                assert response.status in (
                    (403,) if exact else (400, 401, 403)
                )
                assert response.getheader("Set-Cookie") is None
            except OSError as error:
                assert not exact and _transport_denial(error), error


def assert_bridge(gateway, entry, authority, *, reuse=False):
    key = Path("/fixture-key").read_text().strip()
    ca = "/fixture-ca.pem"
    closed(gateway, 8080)
    denied(gateway, 8081, authority, key, ca)
    if reuse:
        denied(
            gateway, 8081, authority, key, ca, Path("/wrong-peer"), exact=True
        )
        return
    closed(entry, 9080)
    denied(entry, 9443, authority, key, ca)


if __name__ == "__main__":
    assert_bridge(*sys.argv[1:4], reuse=sys.argv[4] == "reuse")
