"""Exercise public admission against the disposable Anubis fixture."""

import contextlib
import gzip
import hashlib
import http.client
import json
import re
import sys
import time
import urllib.parse
from html import unescape
from http.cookies import SimpleCookie

jar = {}
browser_headers = {}


def update_cookie_jar(fields, *, persist):
    for name, value in fields:
        if name.lower() != "set-cookie":
            continue
        parsed = SimpleCookie()
        parsed.load(value)
        if not persist:
            continue
        for key, morsel in parsed.items():
            if morsel["max-age"] == "-1":
                jar.pop(key, None)
            else:
                jar[key] = morsel.value


def request(method, path, body=None, headers=None, cookies=None, timeout=10):
    h = {
        "Host": "public.test:9443",
        "Origin": "https://public.test:9443",
        "Accept-Encoding": "gzip",
    }
    h.update(browser_headers)
    h.update(headers or {})
    selected = jar if cookies is None else cookies
    if selected:
        h["Cookie"] = "; ".join((k + "=" + v for k, v in selected.items()))
    c = http.client.HTTPConnection("public-edge", 8080, timeout=timeout)
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    raw = r.read()
    fields = r.getheaders()
    if r.getheader("Content-Encoding") == "gzip":
        raw = gzip.decompress(raw)
    update_cookie_jar(fields, persist=cookies is None)
    result = (
        r.status,
        {k.lower(): v for k, v in fields},
        raw.decode(errors="replace"),
    )
    c.close()
    return result


def stats():
    return json.loads(request("GET", "/stats")[2])["calls"]


def challenge_page():
    assert request("GET", "/")[0] == 200
    baseline = len(stats())
    for path in ["/api/session", "/api/turn"]:
        code, headers, body = request(
            "POST",
            path,
            "{}",
            {"X-Anubis-Status": "PASS", "X-Real-IP": "8.8.8.8"},
        )
        assert code == 403, (path, code, body)
        assert headers["content-type"].startswith("application/json"), headers
        assert json.loads(body)["error"] == {
            "code": "challenge_required",
            "verification_path": "/verify",
        }, body
    assert len(stats()) == baseline
    assert request("DELETE", "/api/session")[0] == 200
    verify_path = "/verify?lang=en"
    code, headers, body = request(
        "GET",
        verify_path,
        headers={
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
            "X-Unused-Fixture": "fixture",
            "Authorization": "Bearer fixture-session",
            "X-Real-IP": "192.0.2.1",
            "X-Request-ID": "5" * 32,
        },
    )
    assert headers.get("x-fixture-anubis-headers") == "checked"
    assert headers["x-fixture-anubis-request-id"] == headers["x-request-id"]
    assert headers["x-request-id"] != "5" * 32
    assert code == 403 and "<html" in body.lower(), (code, body[:200])
    assets = re.findall('(?:href|src)="(/\\.within\\.website/[^"]+)"', body)
    assert any(("/main.mjs" in asset for asset in assets)), assets
    assert any(("/xess/" in asset for asset in assets)), assets
    for asset in assets:
        assert request("GET", unescape(asset))[0] == 200, asset
    return (verify_path, body)


def submit_challenge(verify_path, body):
    match = re.search(
        '<script[^>]*id="anubis_challenge"[^>]*>(.*?)</script>', body, re.S
    )
    assert match, body[:1000]
    challenge = json.loads(unescape(match.group(1)))
    data = challenge["challenge"]
    difficulty = challenge["rules"]["difficulty"]
    nonce = 0
    while True:
        response = hashlib.sha256(
            (data["randomData"] + str(nonce)).encode()
        ).hexdigest()
        if response.startswith("0" * difficulty):
            break
        nonce += 1
    assert nonce < 1000000, nonce
    query = urllib.parse.urlencode(
        {
            "id": data["id"],
            "response": response,
            "nonce": nonce,
            "redir": "https://public.test:9443" + verify_path,
            "elapsedTime": 1000,
        }
    )
    code, headers, body = request(
        "GET", "/.within.website/x/cmd/anubis/api/pass-challenge?" + query
    )
    assert code == 302, (code, body)
    assert headers["location"] == "https://public.test:9443" + verify_path, (
        headers
    )
    assert (
        "Secure" in headers["set-cookie"]
        and "HttpOnly" in headers["set-cookie"]
    ), headers


def verify_redirects(verify_path):
    for path, target in [
        (verify_path, "/?lang=en"),
        ("/verify?lang=zh-TW", "/?lang=zh-TW"),
        ("/verify", "/"),
        ("/verify?lang=fr", "/"),
    ]:
        code, headers, body = request("GET", path)
        assert (code, headers.get("location")) == (302, target), (
            path,
            code,
            headers.get("location"),
        )
    code, headers, body = request(
        "GET", "/verify?redir=https://untrusted.invalid/"
    )
    assert code == 302 and headers["location"] == "/", (code, headers, body)


def verify_session():
    time.sleep(1)
    assert request("POST", "/api/session", '{"query":"fixture"}')[0] == 200
    assert (
        stats()[-1]["method"] == "POST"
        and stats()[-1]["body"] == '{"query":"fixture"}'
    )
    assert stats()[-1]["client_ip"] != "8.8.8.8"
    assert request("POST", "/api/turn", "{}")[0] == 200
    valid = dict(jar)
    bad = {k: "invalid" if "auth" in k else v for k, v in valid.items()}
    assert request("POST", "/api/turn", "{}", cookies=bad)[0] == 403
    assert request("GET", "/.within.website/x/cmd/anubis/api/check")[0] == 404
    assert request("GET", "/_antibot_check")[0] == 404
    for path in (
        "/x/cmd/anubis/api/imprint",
        "/x/cmd/anubis/static/unknown",
        "/x/xess/unknown",
    ):
        assert request("GET", "/.within.website" + path)[0] == 404, path
    return valid


def verify_request_limits():
    assert (
        request("GET", "/", headers={"X-Fixture-Size": "x" * 8192})[0] == 400
    )
    large = {"X-Fixture-" + str(i): "x" * 7000 for i in range(3)}
    assert request("GET", "/", headers=large)[0] == 400
    many = {"X-Fixture-" + str(i): "value" for i in range(65)}
    assert request("GET", "/", headers=many)[0] == 400
    connection = http.client.HTTPConnection("public-edge", 8080, timeout=10)
    with contextlib.closing(connection) as c:
        c.putrequest("GET", "/", skip_host=True)
        c.putheader("Host", "public.test:9443")
        c.putheader("Content-Type", "application/json")
        c.putheader("content-type", "application/json")
        c.endheaders()
        assert c.getresponse().status == 400


def verify_forwarding(valid):
    headers = {
        "Authorization": "Bearer fixture-session",
        "Forwarded": "for=192.0.2.1",
        "X-Forwarded-For": "192.0.2.1",
        "X-Forwarded-Uri": "/unused",
        "X-Forwarded-Host": "unused.test",
        "X-Anubis-Status": "fixture",
        "X-Depositar-Subject": "fixture",
        "X-Unused-Fixture": "fixture",
    }
    cookies = {**valid, "__Host-fixture-guest": "guest"}
    assert request("POST", "/api/turn", "{}", headers, cookies)[0] == 200
    observed = stats()[-1]
    assert observed["has_bearer"] and observed["has_guest"], observed
    assert observed["forwarded_host"] == "public.test:9443", observed
    assert not observed["unlisted_headers"], observed


def main():
    browser_headers.update(json.loads(sys.argv[1]))
    verify_path, body = challenge_page()
    submit_challenge(verify_path, body)
    verify_redirects(verify_path)
    valid = verify_session()
    verify_request_limits()
    verify_forwarding(valid)
    print(
        json.dumps(
            {
                "status": "passed",
                "cookie": valid,
                "upstream_calls": len(stats()),
                "challenge_required_json": True,
                "post_preserved": True,
                "fixed_redirect": True,
                "spoofed_pass_rejected": True,
            }
        )
    )


if __name__ == "__main__":
    main()
