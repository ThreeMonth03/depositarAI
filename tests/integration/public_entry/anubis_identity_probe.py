"""Exercise the disposable entry. Cookie values stay in this process."""

import errno
import json
import os
import re
import sys
import time
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

from front_proxy_probe import (
    assert_local_error,
    assert_response_policy,
)
from probes import audit, client
from probes.client import (
    PASS_NAME,
    PASS_PATH,
    _cookie_header,
    _issue_challenge,
    _native_cookie,
    _read_document,
    _request,
    _response_cookies,
    _solve,
)
from public_entry_fixture import (
    ORIGIN,
    _read_challenge,
)

GUEST_NAME = "__Host-depositar-guest"
API_ROUTES = (
    ("GET", "/api/access"),
    ("POST", "/api/session"),
    ("POST", "/api/turn"),
)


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
        if client.PROXY_TLS:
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


def _proxy_discovery_files():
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


def _proxy_social_preview_and_not_found():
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


def _proxy_catalog_file():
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


def _proxy_policy():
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
    _proxy_discovery_files()
    _proxy_social_preview_and_not_found()
    _proxy_catalog_file()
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


def _proxy_local_denial_and_limit():
    with _request("POST", "/api/turn", payload={"query": "a" * 4096}) as big:
        assert_local_error(big, 413, {"code": "body_limit"}, hsts=True)
    with _request("POST", "/api/turn") as response:
        assert_local_error(
            response,
            403,
            {"code": "challenge_required", "verification_path": "/verify"},
            hsts=True,
        )
    _proxy_expensive_limit(source="client-a", before_limit=403)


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
            rejected.append(audit._audit_id(response))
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


def _proxy_maintenance_limit():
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
    _proxy_expensive_limit(source=source, before_limit=503)


def _proxy_expensive_limit(*, source, before_limit):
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


def _proxy_unavailable(path, status, code):
    with _request("GET", path) as response:
        assert_local_error(response, status, {"code": code}, hsts=True)


def _proxy_without_browser_check():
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


def _proxy_guest_access(patience=0):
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


def _long_proxy_turn():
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


def _invalid_proof_probe():
    query, cookie = _issue_challenge("client-a")
    audit._audit_proof_request(audit._invalid_proof(query), cookie, 403)


def _binding_probe():
    _binding()
    print("cookie and binding passed")


def _expiry_probe(seconds):
    _expiry(int(seconds))
    print("expiry passed")


def main():
    command, *args = sys.argv[1:]
    client.PROXY_TLS = command == "office" or command.startswith("office-")
    actions = {
        "binding": _binding_probe,
        "saturation": _saturation,
        "version-transition": lambda action, age: _version_transition(
            action, age == "1"
        ),
        "adaptive-before-restart": _adaptive_before_restart,
        "adaptive-after-restart": _adaptive_after_restart,
        "native": _native_turn,
        "office": _native_turn,
        "office-policy": _proxy_policy,
        "office-local-denial-and-limit": _proxy_local_denial_and_limit,
        "office-audit": audit._proxy_audit,
        "office-audit-invalid-proof": _invalid_proof_probe,
        "office-audit-proofs": audit._audit_proofs,
        "office-audit-apisix": audit._audit_apisix_rejections,
        "office-audit-rollback": audit._audit_rollback_turn,
        "direct-audit": audit._direct_audit,
        "office-maintenance-limit": _proxy_maintenance_limit,
        "office-unavailable": _proxy_unavailable,
        "office-without-browser-check": _proxy_without_browser_check,
        "office-long-turn": _long_proxy_turn,
        "office-guest-access": _proxy_guest_access,
        "native-trace": _native_trace,
        "mtls-keepalive": _mtls_keepalive,
        "isolated": _isolated,
        "incompatible": _incompatible,
        "unverified-challenge": _reject_unverified_challenge,
        "expiry": _expiry_probe,
    }
    if command in {"native", "office", "office-unavailable"}:
        args[1] = int(args[1])
    elif command == "office-guest-access":
        args = list(map(int, args))
    actions[command](*args)


if __name__ == "__main__":
    main()
