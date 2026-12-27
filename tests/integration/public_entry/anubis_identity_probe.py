"""Exercise the disposable entry. Cookie values stay in this process."""

import errno
import gzip
import json
import os
import re
import socket
import ssl
import sys
import time
from contextlib import ExitStack, closing, contextmanager
from email.utils import parsedate_to_datetime
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from office_edge_probe import (
    TLSConnection,
    assert_local_error,
    assert_response_policy,
)
from public_entry_fixture import (
    BROWSER_HEADERS,
    ORIGIN,
    _challenge_proof,
    _read_challenge,
)

PASS_NAME = re.compile(r"techaro\.lol-anubis-auth-[0-9a-f]{8}\Z")
GUEST_NAME = "__Host-depositar-guest"
OFFICE_TLS = False
SPOOFED_ID = "0123456789abcdef" * 2
AUDIT_QUERY = "synthetic_audit_query"
AUDIT_AGENT = BROWSER_HEADERS["User-Agent"] + " synthetic-audit-agent"
AUDIT_PATH = "/synthetic-audit-path"
AUDIT_IP = "192.0.2.73"
AUDIT_COOKIE = "synthetic-audit-cookie"
PASS_PATH = "/.within.website/x/cmd/anubis/api/pass-challenge?"
API_ROUTES = (
    ("GET", "/api/access"),
    ("POST", "/api/session"),
    ("POST", "/api/turn"),
)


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
    if OFFICE_TLS:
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
        if OFFICE_TLS:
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


def _verify_difficulty(extra, expected, *, source="client-a"):
    _, difficulty = _read_challenge(
        lambda _url: _request("GET", "/verify", extra=extra, source=source),
        max_difficulty=5,
    )
    assert difficulty == expected, ("challenge tier", difficulty)


def _adaptive_before_restart():
    _verify_difficulty(None, 4)
    _verify_difficulty(None, 4, source="client-b")
    _verify_difficulty({"User-Agent": "curl/8.0.0", "Accept-Language": ""}, 5)
    _verify_difficulty({"User-Agent": "curl/8.0.0"}, 5)
    _verify_difficulty({"Accept-Language": ""}, 5)
    _verify_difficulty({"Accept": ""}, 5)

    cookie, _ = _solve(24 * 3600)
    header = _cookie_header(cookie)
    subject, _ = _admitted("GET", "/api/access", header)
    pending = _issue_challenge("client-a")
    Path("/tmp/adaptive-pass.json").write_text(
        json.dumps([header, subject, pending])
    )


def _adaptive_after_restart():
    _verify_difficulty({"User-Agent": "curl/8.0.0"}, 4)
    with _request("GET", "/healthz", source="client-b") as response:
        assert response.status == 200, "health probe still allowed"
        response.read()

    state = Path("/tmp/adaptive-pass.json")
    cookie, subject, pending = json.loads(state.read_text())
    state.unlink()
    retained, _ = _admitted("GET", "/api/access", cookie)
    assert retained == subject, "ordinary pass survives the policy restart"
    _assert_pending_challenge_lost(*pending)
    renewed, _ = _solve(24 * 3600)
    _admitted("GET", "/api/access", _cookie_header(renewed))


def _assert_pending_challenge_lost(query, challenge_cookie):
    with _request(
        "GET", PASS_PATH + query, cookie=challenge_cookie
    ) as response:
        response.read()
        assert response.status == 503, (
            "pending proof after restart",
            response.status,
        )
        assert not any(
            PASS_NAME.fullmatch(name) for name in _response_cookies(response)
        ), "lost challenge must not issue a pass"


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


def _native_cookie(source):
    os.umask(0o077)
    suffix = "-office-anubis" if OFFICE_TLS else "-anubis"
    path = Path("/tmp") / (source + suffix)
    if path.exists():
        return path.read_text()
    item, _ = _solve(24 * 3600, source=source)
    cookie = _cookie_header(item)
    path.write_text(cookie)
    return cookie


def _reject_unverified_challenge():
    with _request(
        "GET", "/api/access", extra={"X-Depositar-Challenge": "YQ.Yg"}
    ) as response:
        assert response.status == 403, response.status
        assert json.load(response)["error"]["code"] == "challenge_required"
        assert GUEST_NAME not in _response_cookies(response)


def _native_trace(query):
    cookie = _native_cookie("client-a")
    with _request(
        "GET",
        "/api/access",
        cookie=cookie,
        extra={"Accept": "application/json; depositar-access=3"},
    ) as response:
        assert response.status == 200, response.status
        access = json.load(response)
        assert access["principal"]["kind"] == "guest"
        policy = access["trace_policy"]
        assert policy["available"] is True
    with _request(
        "POST",
        "/api/session",
        cookie=cookie,
        payload={
            "capture": True,
            "consent_version": policy["consent_version"],
        },
    ) as response:
        assert response.status == 200, response.status
        session = json.load(response)
    assert session["trace"]["enabled"] is True
    identifier = session["trace"]["shared_search_id"]
    assert re.fullmatch(r"[0-9a-f]{32}", identifier)
    with _request(
        "POST",
        "/api/turn",
        cookie=cookie,
        extra={"Authorization": "Bearer " + session["token"]},
        payload={"query": query, "version": 0},
    ) as response:
        assert response.status == 200, response.status
        assert json.loads(_read_document(response))["version"] == 1
    print(identifier)


def _native_connection(cookie, idle_seconds):
    start = time.monotonic()
    time.sleep(idle_seconds)
    elapsed = time.monotonic() - start
    with _request("GET", "/api/access", cookie=cookie) as response:
        assert response.status == 200, (idle_seconds, response.status)
        connection = response.headers["X-Fixture-Connection"]
        assert connection and connection.isdecimal(), "missing TLS socket ID"
        assert json.load(response)["principal"]["kind"] == "guest"
    return connection, elapsed


def _mtls_keepalive():
    cookie = _native_cookie("client-a")
    initial, _ = _native_connection(cookie, 0)
    reused, _ = _native_connection(cookie, 0)
    assert initial == reused, "APISIX did not pool the TLS connection"
    renewed, elapsed = _native_connection(cookie, 4.4)
    assert 4 < elapsed < 5, ("missed APISIX expiry window", elapsed)
    assert reused != renewed, "APISIX retained the TLS connection past 4s"
    _native_connection(cookie, 4.95)
    _native_connection(cookie, 5.05)


def _native_turn(source, expected):
    browser = {"source": source, "cookie": _native_cookie(source)}
    with _request("GET", "/api/access", **browser) as access:
        assert access.status == 200, ("native public access", access.status)
        value = json.load(access)
        assert value["mode"] == "anonymous", "native public access mode"
        assert value["principal"]["kind"] == "guest", "native guest principal"
    with _request("GET", "/", **browser) as home:
        assert home.status == 200, ("native website", home.status)
        assert b'<div id="root"></div>' in _read_document(home), (
            "native static assets"
        )
    with _request(
        "POST",
        "/api/session",
        extra={"Origin": ORIGIN.replace("https:", "http:")},
        **browser,
    ) as denied:
        assert denied.status == 403, ("HTTP origin", denied.status)
    with _request("POST", "/api/session", **browser) as session:
        assert session.status == 200, ("native session", session.status)
        value = json.load(session)
        assert "revision" not in value, "public session revision"
        guest = _response_cookies(session).get(GUEST_NAME)
        assert guest and guest["secure"] and guest["httponly"], "guest flags"
    headers = {
        "Authorization": "Bearer " + value["token"],
        "Forwarded": "for=203.0.113.19",
        "X-Forwarded-For": "203.0.113.19",
        "X-Real-IP": "203.0.113.19",
        "X-Depositar-Client-Network": "203.0.113.0/24",
        "X-Depositar-Subject": "0" * 64,
        "X-Depositar-Edge-Key": "0" * 64,
    }
    with _request(
        "POST",
        "/api/turn",
        extra=headers,
        payload={"query": "氣候", "version": 0},
        **browser,
    ) as turn:
        assert turn.status == expected, ("native turn", turn.status)
        if OFFICE_TLS:
            assert_response_policy(turn.headers, hsts=True)
        result = json.load(turn)
        if expected == 429:
            assert result["error"]["code"] == "guest_quota_exceeded", result
        else:
            assert result["version"] == 1, "search turn committed"
            value = result["result"]
            assert value["search"] is None, "quota fixture returned results"
            assert "revision" not in value, "public turn revision"
            assert "X-BFF-Revision" not in turn.headers, "public source header"


def _office_discovery_files():
    for path in ("/robots.txt", "/.well-known/security.txt"):
        with _request("GET", path) as response:
            assert response.status == 200, (path, response.status)
            assert response.headers.get_content_type() == "text/plain", path
            assert response.headers.get_content_charset() == "utf-8", path
            assert_response_policy(response.headers, hsts=True)
            assert not _response_cookies(response), path
            body = _read_document(response).decode()
        with _request("HEAD", path) as response:
            assert response.status == 200, (path, response.status)
            assert not _response_cookies(response), path
            assert response.read() == b""
        if path == "/robots.txt":
            assert body.startswith("User-agent: *\nAllow: /$\n")
            assert "Disallow: /api/\n" in body
            assert "User-agent: GPTBot\n" in body
        else:
            assert f"Canonical: {ORIGIN}{path}" in body
            assert "Preferred-Languages: zh-TW, en" in body


def _office_social_preview_and_not_found():
    with _request("GET", "/") as home:
        assert home.status == 200
        image = f"{ORIGIN}/social-preview.png".encode()
        assert image in _read_document(home)
    with _request("GET", "/social-preview.png") as preview:
        assert preview.status == 200
        assert preview.headers.get_content_type() == "image/png"
        assert not _response_cookies(preview)
        assert preview.read(8) == b"\x89PNG\r\n\x1a\n"
    with _request(
        "GET", "/missing-page", extra={"Accept": "text/html"}
    ) as missing:
        assert missing.status == 404
        assert missing.headers.get_content_type() == "text/html"
        assert_response_policy(missing.headers, hsts=True)
        assert b"Back to depositar AI" in _read_document(missing)


def _office_catalog_file():
    path = "/catalog.sqlite.gz"
    with _request("GET", path) as response:
        assert response.status == 200
        assert response.headers.get_content_type() == "application/gzip"
        assert "Content-Encoding" not in response.headers
        assert_response_policy(response.headers, hsts=True)
        assert not _response_cookies(response)
        etag = response.headers["ETag"]
        body = response.read()
        assert len(body) == int(response.headers["Content-Length"])
    rest = {"Range": "bytes=1000-", "If-Range": etag}
    with _request("GET", path, extra=rest) as response:
        assert response.status == 206
        assert response.read() == body[1000:]
    with _request("GET", path, extra={"If-None-Match": etag}) as response:
        assert response.status == 304
    with _request("GET", path) as response:
        error = {"code": "rate_limited", "retry_after_seconds": 30}
        assert_local_error(response, 429, error, hsts=True)


def _office_policy():
    with _request("GET", "/") as home:
        assert home.status == 200
        assert_response_policy(home.headers, hsts=True)
        assets = re.findall(
            rb'["\'](/assets/[^"\']+\.(?:js|css))["\']', _read_document(home)
        )
    assert {path.rsplit(b".", 1)[1] for path in assets} == {b"js", b"css"}
    # The preload and stylesheet link can refer to the same asset.
    for asset in dict.fromkeys(assets):
        _assert_asset_policy(asset.decode())
    _office_discovery_files()
    _office_social_preview_and_not_found()
    _office_catalog_file()
    with _request("GET", "/verify") as challenge:
        assert challenge.status == 403
        assert challenge.headers.get_content_type() == "text/html"
        assert_response_policy(challenge.headers, hsts=True, challenge=True)
    with _request("GET", "/api/access") as denied:
        assert denied.status == 403
        assert_response_policy(denied.headers, hsts=True)
    with _request("GET", "/", extra={"Host": "other.test"}) as wrong_host:
        assert_local_error(
            wrong_host, 421, {"code": "misdirected_request"}, hsts=True
        )
    with _request("GET", "/assets/missing-AbCd1234.js") as missing:
        assert missing.status == 404
        assert_response_policy(missing.headers, hsts=True)


def _office_local_denial_and_limit():
    with _request("POST", "/api/turn", payload={"query": "a" * 4096}) as big:
        assert_local_error(big, 413, {"code": "body_limit"}, hsts=True)
    with _request("POST", "/api/turn") as response:
        assert_local_error(
            response,
            403,
            {"code": "challenge_required", "verification_path": "/verify"},
            hsts=True,
        )
    _office_expensive_limit(source="client-a", before_limit=403)


def _audit_id(response):
    ids = response.headers.get_all("X-Request-ID")
    assert ids and len(ids) == 1 and re.fullmatch("[0-9a-f]{32}", ids[0]), (
        "expected one valid response ID"
    )
    assert ids[0] != SPOOFED_ID, "client selected the response ID"
    return ids[0]


def _audit_request(method, path, expected, *, extra=None, **options):
    headers = {
        "User-Agent": AUDIT_AGENT,
        "X-Request-ID": SPOOFED_ID,
        "X-Real-IP": AUDIT_IP,
        "X-Forwarded-For": AUDIT_IP,
        **(extra or {}),
    }
    with _request(method, path, extra=headers, **options) as response:
        assert response.status == expected, ("audit status", response.status)
        for scope in ("Global", "Network"):
            assert f"X-{scope}-RateLimit-Remaining" not in response.headers
        return _audit_id(response), response.read()


def _audit_proof_request(
    query, cookie, status, *, pass_issued=False, extra=None
):
    with _request(
        "GET", PASS_PATH + query, cookie=cookie, extra=extra
    ) as response:
        if status == 429:
            error = json.load(response)["error"]
            assert error["code"] == "rate_limited", error
            delay = error["retry_after_seconds"]
            assert 550 < delay <= 600, delay
            assert response.headers.get_all("Retry-After") == [str(delay)]
        else:
            response.read()
        assert response.status == status, ("proof status", response.status)
        passed = any(
            PASS_NAME.fullmatch(name) and item.value
            for name, item in _response_cookies(response).items()
        )
        assert passed == pass_issued, "pass_cookie"
        return _audit_id(response)


def _invalid_proof(query):
    invalid = dict(parse_qsl(query))
    digest = invalid["response"]
    invalid["response"] = digest[:-1] + ("1" if digest[-1] == "0" else "0")
    return urlencode(invalid)


def _audit_proofs():
    query, cookie = _issue_challenge("client-a")
    ids = {
        "challenge_rejected": _audit_proof_request(
            _invalid_proof(query), cookie, 403
        ),
        "challenge_retry": _audit_proof_request(query, None, 302),
        "challenge_passed": _audit_proof_request(
            query, cookie, 302, pass_issued=True
        ),
    }
    for measurement in (False, True):
        extra = {"X-Fixture-IPv6": "1"} if measurement else None
        query, cookie = _issue_challenge("client-a", extra)
        for _ in range(12):
            _audit_proof_request(
                _invalid_proof(query), cookie, 403, extra=extra
            )
        if measurement:
            _audit_proof_request(
                query, cookie, 302, pass_issued=True, extra=extra
            )
        else:
            _audit_proof_request(query, cookie, 429)
            _solve(
                24 * 3600
            )  # A fresh challenge works over the same office path.
    print(json.dumps(ids))


def _saturation():
    cookie = _native_cookie("client-a")
    extra = {"X-Fixture-Saturated": "1"}
    with _request(
        "GET", "/api/access", source="client-b", extra=extra
    ) as response:
        assert response.status == 403, response.status
        response.read()
    rejected = []
    for _ in range(24):
        with _request(
            "GET", "/api/access", cookie=cookie, extra=extra
        ) as response:
            assert response.status == 429, response.status
            rejected.append(_audit_id(response))
            error = json.load(response)["error"]
            assert error == {"code": "rate_limited", "retry_after_seconds": 5}
    _admitted("GET", "/api/access", cookie)
    print(json.dumps(rejected))


def _version_transition(action, has_max_age):
    os.umask(0o077)
    state = Path("/tmp/anubis-transition.json")
    lifetime = 24 * 3600
    if action == "prepare":
        item, _ = _solve(lifetime, has_max_age=has_max_age)
        cookie = _cookie_header(item)
        subject, _ = _admitted("GET", "/api/access", cookie)
        query, pending = _issue_challenge("client-a")
        state.write_text(json.dumps((cookie, subject, query, pending)))
    else:
        cookie, subject, query, pending = json.loads(state.read_text())
        actual, _ = _admitted("GET", "/api/access", cookie)
        assert actual == subject, "existing pass identity changed"
        _assert_pending_challenge_lost(query, pending)
        item, _ = _solve(lifetime, has_max_age=has_max_age)
        _admitted("GET", "/api/access", _cookie_header(item))
        state.unlink()


def _search_session(source):
    cookie = _native_cookie(source)
    _, response = _audit_request(
        "POST", "/api/session", 200, cookie=cookie, source=source
    )
    return cookie, json.loads(response)["token"]


def _audit_turn(cookie, token, version, expected, *, source="client-a"):
    return _audit_request(
        "POST",
        "/api/turn",
        expected,
        extra={"Authorization": "Bearer " + token, "x-request-id": "9" * 32},
        cookie=cookie,
        source=source,
        payload={"query": AUDIT_QUERY, "version": version},
    )


def _audit_turns():
    cookie, token = _search_session("client-a")
    Path("/audit-secrets.json").write_text(
        json.dumps(
            {
                "pass_cookie": cookie.split("=", 1)[1],
                "search_token": token,
            }
        )
    )
    turn, _ = _audit_turn(cookie, token, 0, 200)
    with _held_connections("conversation-api", 16):
        unavailable, _ = _audit_turn(cookie, token, 1, 503)
    return turn, unavailable


def _audit_rate_limit():
    for _ in range(35):
        with _request("GET", "/healthz", source="client-b") as response:
            if response.status == 429:
                assert json.load(response)["error"]["code"] == "rate_limited"
                return _audit_id(response)
            assert response.status == 200, response.status
            response.read()
    raise AssertionError("APISIX did not rate limit the health route")


def _audit_apisix_rejections():
    source = "client-b"
    cookie, token = _search_session(source)
    for version in (0, 1):
        _audit_turn(cookie, token, version, 200, source=source)
    quota, body = _audit_turn(cookie, token, 2, 429, source=source)
    assert json.loads(body)["error"]["code"] == "guest_quota_exceeded"
    print(json.dumps({"quota": quota, "rate_limit": _audit_rate_limit()}))


def _audit_rollback_turn(source):
    cookie, token = _search_session(source)
    turn, body = _audit_turn(cookie, token, 0, 200, source=source)
    assert json.loads(body)["version"] == 1, "search turn committed"
    print(turn)


@contextmanager
def _held_connections(peer, count):
    with ExitStack() as held:
        for _ in range(count):
            connection = held.enter_context(
                socket.create_connection((peer, 8000), timeout=2)
            )
            connection.sendall(b"GET /healthz HTTP/1.1\r\n")
        # Give Uvicorn time to register the fixture connections.
        time.sleep(0.1)
        yield


def _office_audit():
    issued, _ = _audit_request("GET", "/verify", 403)
    denied, _ = _audit_request(
        "GET",
        AUDIT_PATH + "?query=" + AUDIT_QUERY,
        404,
        cookie="fixture=" + AUDIT_COOKIE,
        extra={
            "Authorization": "Bearer " + AUDIT_COOKIE,
            "X-Fixture-IPv6": "1",
        },
    )
    gated, _ = _audit_request("POST", "/api/turn", 403)
    turn, api_overload = _audit_turns()
    with _held_connections("release-a", 32):
        overload, body = _audit_request("GET", "/healthz", 502)
        assert json.loads(body) == {"error": {"code": "bad_gateway"}}
    print(
        json.dumps(
            {
                "issued": issued,
                "denied": denied,
                "gated": gated,
                "turn": turn,
                "bff_overload": overload,
                "api_overload": api_overload,
            }
        )
    )


def _direct_audit():
    edge, _ = _audit_request("GET", "/healthz", 200)
    with closing(HTTPConnection("release-a", 8000, timeout=4)) as peer:
        peer.request(
            "GET",
            "/_depositar_public/v1/auth",
            headers={
                "Host": urlsplit(ORIGIN).netloc,
                "X-Request-ID": SPOOFED_ID,
            },
        )
        with peer.getresponse() as response:
            assert response.status == 401, response.status
            direct = _audit_id(response)
    print(json.dumps([edge, direct]))


def _office_maintenance_limit():
    source = "client-b"
    with _request("GET", "/verify", source=source) as response:
        assert response.status == 503, response.status
        assert response.headers.get_all("Retry-After") == ["60"]
        assert_response_policy(response.headers, hsts=True, challenge=True)
        assert response.headers.get_all("Content-Type") == [
            "text/html; charset=utf-8"
        ]
        page = response.read().decode("utf-8")
        assert 'data-public-entry-mode="maintenance"' in page
        assert "搜尋服務暫時無法使用" in page
        assert "Search is temporarily unavailable" in page
    with _request("POST", "/api/turn", source=source) as response:
        assert_local_error(
            response, 503, {"code": "public_entry_maintenance"}, hsts=True
        )
    with _request("GET", "/healthz", source=source) as response:
        assert response.status == 200
        assert json.load(response) == {"status": "ok"}
    _office_expensive_limit(source=source, before_limit=503)


def _office_expensive_limit(*, source, before_limit):
    for _ in range(14):
        with _request("POST", "/api/turn", source=source) as response:
            if response.status == 429:
                assert_local_error(
                    response,
                    429,
                    {"code": "rate_limited", "retry_after_seconds": 5},
                    hsts=True,
                )
                return
            assert response.status == before_limit, response.status
            response.read()
    raise AssertionError("entry did not apply its expensive-request limit")


def _office_unavailable(path, status, code):
    with _request("GET", path) as response:
        assert_local_error(response, status, {"code": code}, hsts=True)


def _office_without_browser_check():
    """Expect a page in both languages where a person would see JSON."""
    for path in ("/verify", "/verify?lang=en", PASS_PATH):
        with _request("GET", path) as response:
            assert response.status == 503, (path, response.status)
            headers = response.headers
            assert_response_policy(headers, hsts=True, challenge=True)
            assert headers.get_all("Retry-After") == ["60"]
            assert headers.get_all("Content-Type") == [
                "text/html; charset=utf-8"
            ]
            page = response.read().decode("utf-8")
            assert "目前無法驗證瀏覽器" in page, path
            assert "We can’t verify your browser" in page, path


def _office_guest_access(patience=0):
    """Expect a guest in the first answer that comes from behind the edge."""
    cookie = _native_cookie("client-a")
    deadline = time.monotonic() + patience
    while True:
        waits = time.monotonic() < deadline
        try:
            with _request("GET", "/api/access", cookie=cookie) as response:
                if response.status != 502 or not waits:
                    assert response.status == 200, response.status
                    assert json.load(response)["principal"]["kind"] == "guest"
                    return
        except ConnectionError:
            if not waits:
                raise
        time.sleep(0.5)


def _assert_asset_policy(path):
    with _request("HEAD", path) as asset:
        assert asset.status == 200, (path, asset.status)
        assert_response_policy(asset.headers, hsts=True, immutable=True)
        tag = asset.headers["ETag"]
    assert tag, path
    with _request("GET", path, extra={"If-None-Match": tag}) as unchanged:
        assert unchanged.status == 304, (path, unchanged.status)
        assert_response_policy(unchanged.headers, hsts=True, immutable=True)


def _long_office_turn():
    source = "client-b"
    browser_headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
        "Sec-Fetch-Site": "same-origin",
    }
    pass_cookie, _ = _solve(24 * 3600, source=source, extra=browser_headers)
    with _request(
        "POST",
        "/api/session",
        cookie=_cookie_header(pass_cookie),
        source=source,
        extra=browser_headers,
    ) as session:
        assert session.status == 200, session.status
        guest = _response_cookies(session)[GUEST_NAME]
        token = json.load(session)["token"]
    cookies = "; ".join(_cookie_header(item) for item in (pass_cookie, guest))
    started = time.monotonic()
    with _request(
        "POST",
        "/api/turn",
        cookie=cookies,
        source=source,
        timeout=137,
        extra={
            "Authorization": "Bearer " + token,
            **browser_headers,
        },
        payload={"query": "fixture long search", "version": 0},
    ) as turn:
        assert turn.status == 200, turn.status
        assert json.load(turn)["version"] == 1
    assert time.monotonic() - started >= 120


def _isolated(address, apisix_address):
    key = Path("/run/secrets/fixture-edge-key").read_text().strip()
    headers = {
        "Host": urlsplit(ORIGIN).netloc,
        "X-Depositar-Edge-Key": key,
        "X-Forwarded-For": apisix_address,
        "X-Real-IP": apisix_address,
    }
    with closing(HTTPConnection(address, 8081, timeout=3)) as connection:
        try:
            connection.request("GET", "/", headers=headers)
            assert connection.getresponse().status in {400, 403}, (
                "TLS restriction"
            )
        except OSError as error:
            assert isinstance(error, TimeoutError) or error.errno in {
                errno.ECONNREFUSED,
                errno.EHOSTUNREACH,
                errno.ENETUNREACH,
            }, "unexpected isolated-network error"


def _incompatible():
    cookie = _native_cookie("client-a")
    # Allow two DNS refresh intervals plus time for the replacement to route.
    deadline = time.monotonic() + 25
    for path in ("/", "/api/access"):
        _expect_protocol_mismatch(path, cookie, deadline)


def _expect_protocol_mismatch(path, cookie, deadline):
    started = time.monotonic()
    last = "no response"
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            with _request(
                "GET", path, cookie=cookie, timeout=min(2, remaining)
            ) as response:
                last = response.status
                if last == 409:
                    assert json.load(response) == {
                        "error": {"code": "public_entry_contract_changed"}
                    }
                    return
                assert last in (200, 502, 503, 504), (path, last)
        except (ConnectionError, TimeoutError) as error:
            last = type(error).__name__
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    elapsed = time.monotonic() - started
    raise AssertionError(
        f"public mode refusal did not propagate for {path} "
        f"after {elapsed:.2f}s (last result: {last})"
    )


if __name__ == "__main__":
    if sys.argv[1] == "binding":
        _binding()
        print("cookie and binding passed")
    elif sys.argv[1] == "saturation":
        _saturation()
    elif sys.argv[1] == "version-transition":
        _version_transition(sys.argv[2], sys.argv[3] == "1")
    elif sys.argv[1] == "adaptive-before-restart":
        _adaptive_before_restart()
    elif sys.argv[1] == "adaptive-after-restart":
        _adaptive_after_restart()
    elif sys.argv[1] in {"native", "office"}:
        OFFICE_TLS = sys.argv[1] == "office"
        _native_turn(sys.argv[2], int(sys.argv[3]))
    elif sys.argv[1] == "office-policy":
        OFFICE_TLS = True
        _office_policy()
    elif sys.argv[1] == "office-local-denial-and-limit":
        OFFICE_TLS = True
        _office_local_denial_and_limit()
    elif sys.argv[1] == "office-audit":
        OFFICE_TLS = True
        _office_audit()
    elif sys.argv[1] == "office-audit-invalid-proof":
        OFFICE_TLS = True
        query, cookie = _issue_challenge("client-a")
        _audit_proof_request(_invalid_proof(query), cookie, 403)
    elif sys.argv[1] == "office-audit-proofs":
        OFFICE_TLS = True
        _audit_proofs()
    elif sys.argv[1] == "office-audit-apisix":
        OFFICE_TLS = True
        _audit_apisix_rejections()
    elif sys.argv[1] == "office-audit-rollback":
        OFFICE_TLS = True
        _audit_rollback_turn(sys.argv[2])
    elif sys.argv[1] == "direct-audit":
        _direct_audit()
    elif sys.argv[1] == "office-maintenance-limit":
        OFFICE_TLS = True
        _office_maintenance_limit()
    elif sys.argv[1] == "office-unavailable":
        OFFICE_TLS = True
        _office_unavailable(sys.argv[2], int(sys.argv[3]), sys.argv[4])
    elif sys.argv[1] == "office-without-browser-check":
        OFFICE_TLS = True
        _office_without_browser_check()
    elif sys.argv[1] == "office-long-turn":
        OFFICE_TLS = True
        _long_office_turn()
    elif sys.argv[1] == "office-guest-access":
        OFFICE_TLS = True
        _office_guest_access(*map(int, sys.argv[2:]))
    elif sys.argv[1] == "native-trace":
        _native_trace(sys.argv[2])
    elif sys.argv[1] == "mtls-keepalive":
        _mtls_keepalive()
    elif sys.argv[1] == "isolated":
        _isolated(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "incompatible":
        _incompatible()
    elif sys.argv[1] == "unverified-challenge":
        _reject_unverified_challenge()
    else:
        _expiry(int(sys.argv[2]))
        print("expiry passed")
