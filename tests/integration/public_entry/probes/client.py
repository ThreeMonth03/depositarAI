"""Send browser requests and retain the pass for each source."""

import gzip
import json
import os
import re
import ssl
from email.utils import parsedate_to_datetime
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit

from front_proxy_probe import (
    TLSConnection,
    assert_response_policy,
)
from public_entry_fixture import (
    BROWSER_HEADERS,
    ORIGIN,
    _challenge_proof,
    _read_challenge,
)

PASS_NAME = re.compile(r"techaro\.lol-anubis-auth-[0-9a-f]{8}\Z")
PROXY_TLS = False
PASS_PATH = "/.within.website/x/cmd/anubis/api/pass-challenge?"


def _request(
    method,
    path,
    *,
    cookie=None,
    source="client-a",
    extra=None,
    payload=None,
    timeout=None,
):
    connection = _connection(source, timeout=timeout)
    headers = {
        "Host": urlsplit(ORIGIN).netloc,
        "Origin": ORIGIN,
        "Accept-Encoding": "gzip",
        **BROWSER_HEADERS,
        "User-Agent": BROWSER_HEADERS["User-Agent"]
        + " public-entry-contract-fixture",
        "Connection": "close",
    }
    if cookie:
        headers["Cookie"] = cookie
    body = None
    if method == "POST":
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload or {})
    headers.update(extra or {})
    connection.request(method, path, body=body, headers=headers)
    return connection.getresponse()


def _read_document(response):
    document = response.read()
    if response.getheader("Content-Encoding") == "gzip":
        return gzip.decompress(document)
    return document


def _connection(source, *, timeout=None):
    if PROXY_TLS:
        return TLSConnection(
            source + "-office",
            8443,
            name=urlsplit(ORIGIN).hostname,
            context=ssl.create_default_context(cafile="/office-ca.crt"),
            timeout=timeout or 5,
        )
    return HTTPConnection(source + "-edge", 8080, timeout=timeout or 10)


def _response_cookies(response):
    cookies = SimpleCookie()
    for value in response.headers.get_all("Set-Cookie", []):
        cookies.load(value)
    return cookies


def _cookie_header(cookie):
    return f"{cookie.key}={cookie.coded_value}"


def _issue_challenge(source, extra=None):
    # Reuse the bounded proof-of-work client from the HTTPS Compose fixture.
    challenge_cookie = None

    def fetch(url):
        nonlocal challenge_cookie
        response = _request(
            "GET", url.removeprefix(ORIGIN), source=source, extra=extra
        )
        issued = _response_cookies(response)
        challenge_cookie = "; ".join(
            _cookie_header(cookie)
            for cookie in issued.values()
            if cookie.value
        )
        return response

    data, difficulty = _read_challenge(fetch)
    return _challenge_proof(data, difficulty), challenge_cookie


def _solve(
    lifetime_seconds, *, source="client-a", extra=None, has_max_age=True
):
    query, challenge_cookie = _issue_challenge(source, extra)
    return _redeem(
        query,
        challenge_cookie,
        lifetime_seconds,
        source=source,
        extra=extra,
        has_max_age=has_max_age,
    )


def _redeem(
    query,
    challenge_cookie,
    lifetime_seconds,
    *,
    source="client-a",
    extra=None,
    has_max_age=True,
):
    with _request(
        "GET",
        PASS_PATH + query,
        cookie=challenge_cookie,
        source=source,
        extra=extra,
    ) as response:
        response.read()
        assert response.status == 302, ("solve status", response.status)
        if PROXY_TLS:
            assert_response_policy(response.headers, hsts=True, challenge=True)
        cookies = _response_cookies(response)
        passes = [
            item for name, item in cookies.items() if PASS_NAME.fullmatch(name)
        ]
        assert len(passes) == 1, "expected one suffixed Anubis pass"
        cookie = passes[0]
        expiry = parsedate_to_datetime(cookie["expires"])
        issued = parsedate_to_datetime(response.headers["Date"])
    assert cookie["secure"] and cookie["httponly"], "pass flags"
    assert cookie["samesite"].lower() == "lax", "pass SameSite"
    assert cookie["path"] == "/" and not cookie["domain"], "pass scope"
    max_age = str(lifetime_seconds) if has_max_age else ""
    assert cookie["max-age"] == max_age, "pass Max-Age"
    assert abs((expiry - issued).total_seconds() - lifetime_seconds) <= 2, (
        "pass lifetime"
    )
    return cookie, expiry.timestamp()


def _native_cookie(source):
    os.umask(0o077)
    suffix = "-office-anubis" if PROXY_TLS else "-anubis"
    path = Path("/tmp") / (source + suffix)
    if path.exists():
        return path.read_text()
    item, _ = _solve(24 * 3600, source=source)
    cookie = _cookie_header(item)
    path.write_text(cookie)
    return cookie
