"""Disposable public-entry browser probe and inference counter."""

import argparse
import copy
import gzip
import hashlib
import json
import re
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from http.cookiejar import MozillaCookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import (
    HTTPCookieProcessor,
    HTTPSHandler,
    Request,
    build_opener,
)

ORIGIN = "https://public.test:9443"
API_KEY = "c" * 64
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

TURN_REPLY = {
    "status": "ok",
    "message": "isolated fixture",
    "state": {"topic": "fixture", "time": None, "formats": None},
    "reason": "none",
    "revision": "a" * 40,
    "timing_ms": {},
    "search": None,
    # A successful turn names the plan that produced its state.
    "plan": {
        "action": "new_search",
        "topic": "fixture",
        "time_op": "keep",
        "time": None,
        "formats": "keep",
    },
}


def _backend_get(handler, path, root, version_requests, counter, counter_lock):
    if path.path == "/v1/version":
        authenticated = (
            handler.headers.get("Authorization") == "Bearer " + API_KEY
        )
        with counter_lock:
            version_requests.append(
                {
                    "method": "GET",
                    "path": path.path,
                    "status": 200 if authenticated else 401,
                }
            )
        if not authenticated:
            return handler.reply(401, {"error": "invalid_api_key"})
        override = root / "backend-version.json"
        value = (
            json.loads(override.read_text())
            if override.exists()
            else {
                "revision": "a" * 40,
                "catalog_manifest_sha256": "b" * 64,
            }
        )
        return handler.reply(200, value)
    if path.path == "/__version_calls":
        with counter_lock:
            snapshot = list(version_requests)
        return handler.reply(200, {"requests": snapshot})
    if path.path == "/__calls":
        with counter_lock:
            snapshot = dict(counter)
        return handler.reply(200, snapshot)
    return handler.reply(404, {})


def _turn_response(handler, root, counter, counter_lock, *, long_turn=False):
    if handler.headers.get("Authorization") != "Bearer " + API_KEY:
        return handler.reply(401, {"error": "invalid_api_key"})
    # The host test makes this file to have the API turn work away unrun.
    if (root / "turn-busy").exists():
        return handler.reply(
            429, {"error": {"code": "busy"}}, [("Retry-After", "1")]
        )
    if long_turn:
        with counter_lock:
            counter["long_turn_active"] = True
        try:
            time.sleep(120)
        finally:
            with counter_lock:
                counter["long_turn_active"] = False
    with counter_lock:
        counter["calls"] += 1
    held = root / "hold-turn"
    deadline = time.monotonic() + 8
    while held.exists():
        if time.monotonic() >= deadline:
            return handler.reply(504, {"error": {"code": "fixture_timeout"}})
        time.sleep(0.02)
    return handler.reply(200, TURN_REPLY)


def _client_source(account):
    # The disposable TLS front maps these labels to fixed synthetic IPs.
    matched = re.match(r"^source-([1-7])-", account)
    return {"X-Fixture-Source": matched[1]} if matched else {}


def _burst_request(item, browsers, action, context, barrier):
    account = item["account"]
    (cookies, token) = browsers[account]
    jar = MozillaCookieJar()
    for cookie in cookies:
        jar.set_cookie(copy.copy(cookie))
    opener = build_opener(
        HTTPCookieProcessor(jar), HTTPSHandler(context=context)
    )
    opener.addheaders = list(BROWSER_HEADERS.items())
    headers = {
        "Origin": ORIGIN,
        "Content-Type": "application/json",
        **_client_source(account),
    }
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    outgoing = Request(
        ORIGIN + ("/api/turn" if action == "turn" else "/api/session"),
        data=json.dumps(item["payload"]).encode(),
        headers=headers,
        method="POST",
    )
    barrier.wait(timeout=5)
    try:
        response = opener.open(outgoing, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        raw = response.read(16384)
        status = response.status
        if status in (429, 503):
            (delay,) = response.headers.get_all("Retry-After", [])
            assert re.fullmatch(r"[1-9][0-9]*", delay), delay
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        value = None
    error = value.get("error") if isinstance(value, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return {"account": account, "status": status, "code": code}


def _read_challenge(fetch, *, max_difficulty=4):
    with fetch(ORIGIN + "/verify") as response:
        if response.status != 403:
            raise ValueError("fixture expected fresh Anubis challenge")
        raw = response.read(128 * 1024)
        if response.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        text = raw.decode("utf-8")
    match = re.search(
        '<script[^>]*id="anubis_challenge"[^>]*>(.*?)</script>', text, re.S
    )
    if not match:
        raise ValueError("fixture expected bounded Anubis challenge")
    challenge = json.loads(unescape(match[1]))
    if (
        type(challenge) is not dict
        or type(challenge.get("challenge")) is not dict
        or type(challenge.get("rules")) is not dict
    ):
        raise ValueError("fixture expected bounded Anubis challenge")
    (data, difficulty) = (
        challenge["challenge"],
        challenge["rules"].get("difficulty"),
    )
    if type(difficulty) is not int or not 1 <= difficulty <= max_difficulty:
        raise ValueError("fixture challenge difficulty exceeded")
    return (data, difficulty)


def _challenge_proof(data, difficulty):
    for nonce in range(1000000):
        digest = hashlib.sha256(
            (data["randomData"] + str(nonce)).encode()
        ).hexdigest()
        if digest.startswith("0" * difficulty):
            break
    else:
        raise ValueError("fixture challenge budget exceeded")
    return urlencode(
        {
            "id": data["id"],
            "response": digest,
            "nonce": nonce,
            "redir": ORIGIN + "/verify",
            "elapsedTime": 1000,
        }
    )


def _verify_challenge(jar, opener, payload, account):
    _renew_fixture_challenge(jar, payload)

    def fetch(url):
        try:
            return opener.open(
                Request(
                    url,
                    headers={
                        "Accept-Encoding": "gzip",
                        **_client_source(account),
                    },
                ),
                timeout=10,
            )
        except HTTPError as error:
            return error

    saved = Path("/tmp/" + account + ".challenge")
    if payload and payload.get("redeem_only"):
        return _redeem_challenge(jar, fetch, saved.read_text())
    (data, difficulty) = _read_challenge(fetch)
    query = _challenge_proof(data, difficulty)
    if payload and payload.get("prepare_only"):
        saved.write_text(query)
        jar.save(ignore_discard=True, ignore_expires=True)
        print(json.dumps({"status": 403}))
        return None
    _redeem_challenge(jar, fetch, query)
    return None


def _redeem_challenge(jar, fetch, query):
    with fetch(
        ORIGIN + "/.within.website/x/cmd/anubis/api/pass-challenge?" + query
    ) as response:
        response.read(128 * 1024)
        result = {
            "status": response.status,
            "request_id": response.headers.get("X-Request-ID"),
        }
        if response.status in (429, 503):
            result["retry_after"] = response.headers.get_all("Retry-After", [])
    jar.save(ignore_discard=True, ignore_expires=True)
    print(json.dumps(result))


def _probe_request(action, account, payload, headers, data, method):
    if action == "counter":
        url = "http://conversation-api:8000/__calls"
    elif action in ("access", "health"):
        url = ORIGIN + ("/api/access" if action == "access" else "/healthz")
        if action == "access":
            headers = {
                **headers,
                "Accept": "application/json; depositar-access=3",
            }
    elif action in ("session-status", "session-withdraw", "session-delete"):
        (url, method, data, headers) = _session_management_request(
            action, account, payload
        )
    else:
        url = ORIGIN + (
            payload["path"]
            if action == "path"
            else "/api/turn"
            if action == "turn"
            else "/api/session"
        )
        method = payload.get("method", "POST") if action == "path" else "POST"
        data = json.dumps(
            {"query": "氣候", "version": 0}
            if action == "path"
            else payload or {}
        ).encode()
        headers = {"Origin": ORIGIN, "Content-Type": "application/json"}
        if action == "turn":
            saved = json.loads(
                Path("/tmp/" + account + ".session").read_text()
            )
            headers["Authorization"] = "Bearer " + saved["token"]
        if action in ("spoof", "path"):
            headers.update(
                {
                    "X-Depositar-Subject": "a" * 64,
                    "X-Depositar-Edge-Key": "d" * 64,
                    "X-Userinfo": "untrusted",
                    "X-ID-Token": "untrusted",
                }
            )
            if action == "path":
                stolen = json.loads(Path("/tmp/alice.session").read_text())
                headers["Authorization"] = "Bearer " + stolen["token"]
    return (url, method, data, headers)


def _probe_result(action, account, jar, response, raw):
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        value = None
    if action == "session" and response.status == 200:
        Path("/tmp/" + account + ".session").write_text(json.dumps(value))
    jar.save(ignore_discard=True, ignore_expires=True)
    # Session tokens and cookies stay inside the disposable probe container.
    if isinstance(value, dict) and "token" in value:
        value = {key: val for (key, val) in value.items() if key != "token"}
    cookie_flags = [
        {
            "name": cookie.name,
            "secure": cookie.secure,
            "path": cookie.path,
            "domain_specified": cookie.domain_specified,
            "http_only": "HttpOnly" in cookie._rest,
            "same_site": cookie._rest.get("SameSite"),
        }
        for cookie in jar
        if cookie.domain == "public.test"
    ]
    print(
        json.dumps(
            {
                "status": response.status,
                "value": value,
                "cookies": cookie_flags,
                "retry_after": response.headers.get_all("Retry-After", []),
            }
        )
    )


def serve(directory):
    """Serve the deterministic backend on the disposable internal network."""
    root = Path(directory)
    counter = {"calls": 0}
    version_requests = []
    counter_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, status, value, headers=()):
            body = json.dumps(value, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlsplit(self.path)
            return _backend_get(
                self, path, root, version_requests, counter, counter_lock
            )

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length > 4096:
                return self.reply(413, {})
            body = self.rfile.read(length)
            if self.path == "/v1/turn":
                long_turn = (root / "allow-long-turn").is_file() and (
                    json.loads(body).get("query") == "fixture long search"
                )
                return _turn_response(
                    self, root, counter, counter_lock, long_turn=long_turn
                )
            return self.reply(404, {})

    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()


def burst(directory, payload):
    """Send at most twelve requests together with isolated browser snapshots.

    Cookie/session files are read before threads start and never written by
    workers. Results intentionally contain no session tokens or cookie values.
    """
    root = Path(directory)
    if (
        type(payload) is not dict
        or set(payload) != {"action", "requests"}
        or payload["action"] not in {"turn", "session"}
        or (type(payload["requests"]) is not list)
        or (not 1 <= len(payload["requests"]) <= 12)
    ):
        raise ValueError(
            "bounded burst fixture requires one through twelve requests"
        )
    action = payload["action"]
    browsers = {}
    for item in payload["requests"]:
        if (
            type(item) is not dict
            or set(item) != {"account", "payload"}
            or type(item["account"]) is not str
            or (not item["account"].isascii())
            or (not item["account"].replace("-", "").isalnum())
            or (not 1 <= len(item["account"]) <= 64)
            or (type(item["payload"]) is not dict)
        ):
            raise ValueError("invalid bounded burst fixture request")
        account = item["account"]
        if account not in browsers:
            jar = MozillaCookieJar("/tmp/" + account + ".cookies")
            jar.load(ignore_discard=True, ignore_expires=True)
            token = None
            if action == "turn":
                token = json.loads(
                    Path("/tmp/" + account + ".session").read_text()
                )["token"]
            browsers[account] = (tuple(jar), token)
    barrier = threading.Barrier(len(payload["requests"]))
    context = ssl.create_default_context(cafile=root / "tls.crt")

    def request(item):
        return _burst_request(item, browsers, action, context, barrier)

    with ThreadPoolExecutor(max_workers=len(payload["requests"])) as workers:
        return {"results": list(workers.map(request, payload["requests"]))}


def _session_management_request(action, account, payload):
    options = payload or {}
    method = options.get(
        "method",
        {
            "session-status": "GET",
            "session-withdraw": "PATCH",
            "session-delete": "DELETE",
        }[action],
    )
    url = ORIGIN + "/api/session" + options.get("query", "")
    data = (
        json.dumps(options.get("body", {"capture": False})).encode()
        if method == "PATCH"
        else None
    )
    headers = {"Content-Type": "application/json"} if data else {}
    origin = options.get("origin", None if method == "GET" else ORIGIN)
    if origin is not None:
        headers["Origin"] = origin
    owner = options.get("token_account", account)
    if owner is not None:
        saved = json.loads(Path("/tmp/" + owner + ".session").read_text())
        headers["Authorization"] = "Bearer " + options.get(
            "token", saved["token"]
        )
    if options.get("spoof"):
        headers.update(
            {
                "X-Depositar-Subject": "a" * 64,
                "X-Depositar-Principal-Kind": "guest",
                "X-Depositar-Edge-Key": "d" * 64,
            }
        )
    return (url, method, data, headers)


def _renew_fixture_challenge(jar, payload):
    if not payload or not payload.get("renew"):
        return
    for cookie in list(jar):
        if "anubis" in cookie.name.lower():
            jar.clear(cookie.domain, cookie.path, cookie.name)


def probe(action, account, directory, payload=None):
    if action == "burst":
        print(json.dumps(burst(directory, payload)))
        return None
    root = Path(directory)
    jar = MozillaCookieJar("/tmp/" + account + ".cookies")
    if Path(jar.filename).exists():
        jar.load(ignore_discard=True, ignore_expires=True)
    context = ssl.create_default_context(cafile=root / "tls.crt")
    opener = build_opener(
        HTTPCookieProcessor(jar), HTTPSHandler(context=context)
    )
    opener.addheaders = list(BROWSER_HEADERS.items())
    headers = {}
    data = None
    method = "GET"
    if action == "verify":
        return _verify_challenge(jar, opener, payload, account)
    (url, method, data, headers) = _probe_request(
        action, account, payload, headers, data, method
    )
    request = Request(
        url,
        data=data,
        headers={**headers, **_client_source(account)},
        method=method,
    )
    try:
        response = opener.open(request, timeout=10)
    except HTTPError as error:
        response = error
    raw = response.read(16384)
    _probe_result(action, account, jar, response, raw)
    return None


STORAGE_FORWARD_COUNT = Path("/tmp/storage-forward-count")


def audit_api():
    """Start the real API boundary with a deterministic, in-memory backend."""
    from depositarai.api.conversation.app import create_app
    from depositarai.api.shared.config import Settings
    from tests.support.dataset_fixtures import ConversationFixture
    from tests.support.empty_catalog import readable_catalog

    settings = Settings(
        "a" * 40, "b" * 64, Path("/catalog"), Path("/fixture/api-key")
    )
    backend = ConversationFixture()
    # A topic consists of words of the message, here the probe's AUDIT_QUERY.
    backend.plan = {"kind": "new_search", "topic": "synthetic_audit_query"}
    app = create_app(settings, backend)

    async def with_catalog(scope, receive, send):
        if scope["type"] == "lifespan":
            with readable_catalog():
                await app(scope, receive, send)
        else:
            await app(scope, receive, send)

    return with_catalog


def observed_web_app():
    from depositarai.website_backend.app import create_app
    from depositarai.website_backend.origin import NATIVE_PUBLIC_PREFIX

    app = create_app()

    def count_forward():
        with STORAGE_FORWARD_COUNT.open("ab") as stream:
            stream.write(b"1")

    async def count_forwarded_requests(scope, receive, send):
        if scope["type"] == "http" and scope["path"] in (
            NATIVE_PUBLIC_PREFIX + "/api/session",
            NATIVE_PUBLIC_PREFIX + "/api/turn",
        ):
            count_forward()
        await app(scope, receive, send)

    return count_forwarded_requests


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("serve", "probe"))
    parser.add_argument("--directory", default="/fixture")
    parser.add_argument("--action")
    parser.add_argument("--account", default="anonymous")
    parser.add_argument("--payload")
    args = parser.parse_args()
    if args.role == "serve":
        serve(args.directory)
    else:
        probe(
            args.action,
            args.account,
            args.directory,
            json.loads(args.payload or "null"),
        )
