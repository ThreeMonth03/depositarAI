"""Verify request IDs, abuse events and overload responses."""

import json
import re
import socket
import time
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from probes.client import (
    PASS_NAME,
    PASS_PATH,
    _issue_challenge,
    _native_cookie,
    _request,
    _response_cookies,
    _solve,
)
from public_entry_fixture import (
    BROWSER_HEADERS,
    ORIGIN,
)

SPOOFED_ID = "0123456789abcdef" * 2
AUDIT_QUERY = "synthetic_audit_query"
AUDIT_AGENT = BROWSER_HEADERS["User-Agent"] + " synthetic-audit-agent"
AUDIT_PATH = "/synthetic-audit-path"
AUDIT_IP = "192.0.2.73"
AUDIT_COOKIE = "synthetic-audit-cookie"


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
            )  # A fresh challenge works over the same proxy path.
    print(json.dumps(ids))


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


def _proxy_audit():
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
                "website_overload": overload,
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
