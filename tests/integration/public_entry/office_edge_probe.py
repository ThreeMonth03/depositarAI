"""Probe the origin without exposing the synthetic client key or headers."""

import json
import re
import socket
import ssl
import sys
from email.utils import parsedate_to_datetime
from http.client import HTTPSConnection


def assert_response_policy(headers, *, hsts, challenge=False, immutable=False):
    expected = {
        "X-Content-Type-Options": ["nosniff"],
        "X-Frame-Options": ["DENY"],
        "Referrer-Policy": ["no-referrer"],
        "Permissions-Policy": ["geolocation=(), camera=(), microphone=()"],
        "Strict-Transport-Security": ["max-age=86400"] if hsts else [],
        "Cache-Control": [
            "public, max-age=31536000, immutable" if immutable else "no-store"
        ],
    }
    for name, values in expected.items():
        assert headers.get_all(name, []) == values, name
    policies = headers.get_all("Content-Security-Policy", [])
    assert len(policies) == 1, "single CSP"
    directives = set(policies[0].split("; "))
    script = "script-src 'self'"
    if challenge:
        script += (
            " 'sha256-27M3gTX4iX5PTS261Xq9GlcauuW5vqWGdL7OG9o2GrA='"
            " 'wasm-unsafe-eval'"
        )
        assert "font-src 'self' data:" in directives
    assert script in directives
    assert "frame-ancestors 'none'" in directives
    worker = "worker-src 'self' blob:" if challenge else "worker-src 'none'"
    assert worker in directives


def assert_local_error(response, status, error, *, hsts):
    assert response.status == status, (status, response.status)
    headers = response.headers
    assert_response_policy(headers, hsts=hsts)
    assert headers.get_all("Content-Type") == ["application/json"]
    seconds = error.get("retry_after_seconds")
    if error["code"] == "public_entry_maintenance":
        seconds = 60
    retry_after = [str(seconds)] if seconds is not None else []
    actual = headers.get_all("Retry-After", [])
    assert actual == retry_after, (retry_after, actual)
    allowed = {
        "server",
        "date",
        "content-length",
        "connection",
        "content-type",
        "content-security-policy",
        "x-content-type-options",
        "x-frame-options",
        "referrer-policy",
        "permissions-policy",
        "strict-transport-security",
        "cache-control",
        "retry-after",
        "x-request-id",
    }
    assert {name.lower() for name in headers} <= allowed
    assert json.load(response) == {"error": error}


def assert_maintenance(
    response,
    *,
    hsts,
    api=False,
    challenge=False,
    retry_after="60",
    planned=False,
):
    assert response.status == 503, response.status
    headers = response.headers
    assert_response_policy(headers, hsts=hsts, challenge=challenge)
    assert headers.get_all("Retry-After") == [retry_after]
    assert headers.get("X-DepositAR-Maintenance") == (
        "planned" if planned else None
    )
    if api:
        assert headers.get_all("Content-Type") == ["application/json"]
        assert json.load(response) == {
            "error": {"code": "public_entry_maintenance"}
        }
        return
    assert headers.get_all("Content-Type") == ["text/html; charset=utf-8"]
    page = response.read().decode("utf-8")
    assert 'data-public-entry-mode="maintenance"' in page
    assert "prefers-color-scheme: dark" in page
    assert not re.search(r"\b(?:src|href)\s*=|\burl\s*\(|@import", page)
    if retry_after == "60":
        assert "<time>" not in page and "目前還不確定何時會恢復" in page
        assert "<h1>搜尋服務暫時無法使用</h1>" in page
    else:
        time = parsedate_to_datetime(retry_after).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
        assert f"<time>{time}</time>" in page
        assert "服務維護中" in page and "Service maintenance" in page


class TLSConnection(HTTPSConnection):
    def __init__(
        self, address, port, *, name, context, timeout=5, receive_buffer=None
    ):
        super().__init__(address, port, timeout=timeout, context=context)
        self.name = name
        self.receive_buffer = receive_buffer

    def connect(self):
        if self.receive_buffer is None:
            raw = socket.create_connection(
                (self.host, self.port), self.timeout
            )
        else:
            raw = socket.socket()
        try:
            if self.receive_buffer is not None:
                raw.settimeout(self.timeout)
                raw.setsockopt(
                    socket.SOL_SOCKET, socket.SO_RCVBUF, self.receive_buffer
                )
                raw.connect((self.host, self.port))
            self.sock = self._context.wrap_socket(
                raw, server_hostname=self.name
            )
        except OSError:
            raw.close()
            raise


def check_origin(address, port, name, authority, expected, client):
    context = ssl.create_default_context(cafile="/origin-ca.crt")
    if client == "client":
        context.load_cert_chain("/client.crt", "/client.key")
    connection = TLSConnection(address, int(port), name=name, context=context)
    supplied = "1234567890abcdef" * 2
    try:
        connection.request(
            "GET",
            "/healthz",
            headers={
                "Host": authority,
                "X-Real-IP": "203.0.113.14",
                "X-Request-ID": supplied,
            },
        )
        with connection.getresponse() as response:
            if expected == "tls-denied":
                assert response.status == 400, response.status
            elif expected == "502":
                assert_local_error(
                    response, 502, {"code": "bad_gateway"}, hsts=False
                )
            else:
                assert response.status == int(expected), response.status
                request_id = response.headers["X-Request-ID"]
                assert re.fullmatch(r"[0-9a-f]{32}", request_id)
                assert (request_id == supplied) == (expected == "200")
                response.read()
    except ssl.SSLError as error:
        assert expected == "tls-denied", error
    finally:
        connection.close()


if __name__ == "__main__":
    check_origin(*sys.argv[1:])
