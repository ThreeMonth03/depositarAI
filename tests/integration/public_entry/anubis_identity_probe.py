"""Exercise the disposable entry. Cookie values stay in this process."""

from email.utils import parsedate_to_datetime
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import re
import sys
import time
from urllib.parse import urlsplit

from public_entry_fixture import ORIGIN, _challenge_proof, _read_challenge


PASS_NAME = re.compile(r"techaro\.lol-anubis-auth-[0-9a-f]{8}\Z")
GUEST_NAME = "__Host-depositar-guest"
API_ROUTES = (
    ("GET", "/api/access"),
    ("POST", "/api/session"),
    ("POST", "/api/turn"),
)


def _request(method, path, *, cookie=None, source="client-a"):
    connection = HTTPConnection(source + "-edge", 8080, timeout=10)
    headers = {
        "Host": urlsplit(ORIGIN).netloc,
        "Origin": ORIGIN,
        "Accept-Encoding": "gzip",
        "User-Agent": "public-entry-contract-fixture",
        "Connection": "close",
    }
    if cookie:
        headers["Cookie"] = cookie
    body = None
    if method == "POST":
        headers["Content-Type"] = "application/json"
        body = "{}"
    connection.request(method, path, body=body, headers=headers)
    return connection.getresponse()


def _response_cookies(response):
    cookies = SimpleCookie()
    for value in response.headers.get_all("Set-Cookie", []):
        cookies.load(value)
    return cookies


def _cookie_header(cookie):
    return f"{cookie.key}={cookie.coded_value}"


def _solve(lifetime_seconds, *, source="client-a"):
    # Reuse the bounded proof-of-work client from the HTTPS Compose fixture.
    challenge_cookie = None

    def fetch(url):
        nonlocal challenge_cookie
        response = _request("GET", url.removeprefix(ORIGIN), source=source)
        issued = _response_cookies(response)
        challenge_cookie = "; ".join(
            _cookie_header(cookie)
            for cookie in issued.values()
            if cookie.value
        )
        return response

    data, difficulty = _read_challenge(fetch)
    query = _challenge_proof(data, difficulty)
    path = "/.within.website/x/cmd/anubis/api/pass-challenge?" + query
    with _request(
        "GET", path, cookie=challenge_cookie, source=source
    ) as response:
        response.read()
        assert response.status == 302, ("solve status", response.status)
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
    assert not cookie["max-age"], "Anubis pass uses Expires"
    assert abs((expiry - issued).total_seconds() - lifetime_seconds) <= 2, (
        "pass lifetime"
    )
    return cookie, expiry.timestamp()


def _admitted(method, path, cookie, *, issues_guest=True, source="client-a"):
    with _request(method, path, cookie=cookie, source=source) as response:
        assert response.status == 200, (method, path, response.status)
        kind = response.headers.get("X-Fixture-Kind")
        subject = response.headers.get("X-Fixture-Subject", "")
        guest = _response_cookies(response).get(GUEST_NAME)
    assert kind == "guest", "upstream guest principal"
    assert re.fullmatch(r"[a-f0-9]{64}", subject), "upstream subject"
    assert (guest is not None) == issues_guest, "guest cookie issuance"
    return subject, guest


def _denied(label, cookie, *, routes=API_ROUTES, source="client-a"):
    for method, path in routes:
        with _request(method, path, cookie=cookie, source=source) as response:
            assert response.status == 403, (
                label,
                method,
                path,
                response.status,
            )
            assert response.headers.get_content_type() == "application/json", (
                label,
                method,
                path,
                response.headers.get_content_type(),
            )
            assert json.load(response) == {
                "error": {
                    "code": "challenge_required",
                    "verification_path": "/verify",
                }
            }, (label, method, path)
            assert GUEST_NAME not in _response_cookies(response), (label, path)
            assert "X-Fixture-Subject" not in response.headers, (label, path)


def _binding():
    access_only = API_ROUTES[:1]
    _denied("missing pass", None, routes=access_only)
    first, _ = _solve(24 * 3600)
    first_header = _cookie_header(first)
    subject, guest = _admitted("GET", "/api/access", first_header)
    for method, path in API_ROUTES:
        repeated, _ = _admitted(method, path, first_header)
        assert repeated == subject, ("same pass without guest cookie", path)
    remembered, _ = _admitted(
        "GET", "/api/access", _cookie_header(guest), issues_guest=False
    )
    assert remembered == subject, "guest cookie retains subject"

    second, _ = _solve(24 * 3600)
    second_header = _cookie_header(second)
    different, _ = _admitted("GET", "/api/access", second_header)
    assert different != subject, "fresh pass gets a different subject"

    signed, signature = first.value.rsplit(".", 1)
    flipped = "B" if signature[0] == "A" else "A"
    _denied(
        "changed signature", f"{first.key}={signed}.{flipped}{signature[1:]}"
    )
    _denied("changed source address", first_header, source="client-b")
    alternate, _ = _solve(24 * 3600, source="client-b")
    _admitted(
        "GET", "/api/access", _cookie_header(alternate), source="client-b"
    )
    _denied(
        "duplicate pass cookie",
        first_header + "; " + second_header,
        routes=access_only,
    )
    _denied(
        "quoted pass cookie",
        f'{first.key}="{first.value}"',
        routes=access_only,
    )


def _expiry(lifetime_seconds):
    cookie, expires = _solve(lifetime_seconds)
    header = _cookie_header(cookie)
    _admitted("GET", "/api/access", header)
    time.sleep(max(0, expires - time.time() + 1))
    # Send the unchanged pass explicitly after Expires. Cookie-jar eviction
    # would test absence instead of Anubis's validation of the signed expiry.
    _denied("expired pass", header)


if __name__ == "__main__":
    if sys.argv[1] == "binding":
        _binding()
        print("cookie and binding passed")
    else:
        _expiry(int(sys.argv[2]))
        print("expiry passed")
