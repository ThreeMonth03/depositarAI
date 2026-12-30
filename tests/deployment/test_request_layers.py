"""Compare what the servers on the way of a request have to agree on."""

import asyncio
import json
import logging
import math
import re
import unittest
from functools import cache
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import get_args
from unittest.mock import patch

import httpx

from depositarai.api.conversation.context import TURN_DEADLINE_S
from depositarai.api.conversation.overview.reply import OVERVIEW_DEADLINE_S
from depositarai.api.shared import readiness
from depositarai.api.shared.admission import SEARCH_WAIT_SECONDS
from depositarai.http_server.responses import json_response
from depositarai.operations.deployment import (
    entry_settings,
    front_proxy_config,
    gateway_config,
    proxy_tls_config,
    tls,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.shared.paths import repository_root
from depositarai.site import BUILT_IN
from depositarai.website_backend.app import create_app
from depositarai.website_backend.boundary import MAX_BODY_BYTES
from depositarai.website_backend.overview import OVERVIEW_WAIT_SECONDS
from depositarai.website_backend.public_models import ErrorCode
from depositarai.website_backend.redis_sessions import TURN_LEASE_SECONDS
from depositarai.website_backend.upstream import (
    OVERVIEW_BUDGET,
    OVERVIEW_TIMEOUT,
    READ_MARGIN_SECONDS,
    TURN_TIMEOUT,
)
from tests.http_server.test_routes import django_methods
from tests.support.web_support import SETTINGS, FakeUpstream

ROOT = repository_root()
ORIGIN = "https://office.example.test"
PROXY_READ = r'(?:proxy_read_timeout |"read": )(\d+)'
CATALOG_SEND = (
    r"(?:location (?:= /catalog\.sqlite\.gz|@catalog) \{"
    r'|"http_server_location_configuration_snippet": ")'
    r"(?s:.*?)(?<!_)send_timeout (\d+)s;"
)


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def values(pattern, text):
    found = [int(value) for value in re.findall(pattern, text)]
    assert found, pattern
    return found


@cache
def servers():
    """Render the servers of the site, from the website outwards."""
    policy = entry_settings.K3sEntryPolicy(ORIGIN, Path("/tls"))
    with patch.object(tls, "certificate_serial", return_value="AA"):
        assets = entry_settings.render(
            policy,
            dns_service_ip="203.0.113.53",
            internal_cidrs=["203.0.113.0/25"],
            front_machine_peer="192.0.2.7",
            client_fingerprints=["a" * 64],
        )
    vm = front_proxy_config.render_front_proxy(
        ORIGIN,
        "origin.example.test",
        "192.0.2.7",
        proxy_tls_config.PORT,
        client_cidrs=("192.0.2.0/24",),
    )
    entry = assets["entrySettings"]
    return {
        # The website's own nginx, with what its public listener includes.
        "website": assets["gatewaySettings"]["active.conf"]
        + read("deploy/config/web-nginx/http.conf").replace(
            "include /etc/nginx/audit-route.conf;",
            read("deploy/config/web-nginx/audit-route.conf"),
        )
        + read("deploy/config/web-nginx/public-website.conf")
        + read("deploy/config/web-nginx/website-server.conf")
        + read("deploy/config/web-nginx/website-static.conf"),
        "routes": entry["apisix.yaml"],
        "gateway": entry["config.yaml"],
        "entry": entry["antibot-nginx.conf"],
        "origin": assets["officeOriginSettings"]["nginx.conf"],
        "office": vm.decode(),
    }


def nginx_map(text, key, variable):
    header = f"map {key} ${variable} {{"
    _, block = text.split(header)
    rows = (
        re.split(r"^\s*}", block, maxsplit=1, flags=re.M)[0]
        .strip()
        .splitlines()
    )
    rules = {}
    for row in rows:
        match, value = row.strip().removesuffix(";").rsplit(maxsplit=1)
        match = match.strip('"')
        if not match.startswith("~"):
            match = match.lower()
        assert match not in rules
        rules[match] = value
    return rules


def mapped(rules, key):
    """nginx tries literal strings first, then regular expressions in order."""
    if key.lower() in rules:
        return rules[key.lower()]
    for pattern, value in rules.items():
        if pattern.startswith("~") and re.match(pattern[1:], key):
            return value
    return rules["default"]


def test_route_labels():
    web = create_app(SETTINGS, FakeUpstream())
    labels = {path: web.audit.routes[path] for path in django_methods(web)}
    assert "other" not in labels.values()

    # The audit fallback must also cover unknown API requests.
    async def unknown():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(web), base_url=ORIGIN
        ) as client:
            await client.get("/api/unknown")

    with patch.object(logging.getLogger("depositar.abuse"), "log") as log:
        asyncio.run(unknown())
    assert json.loads(log.call_args.args[1])["route"] == "other"

    configs = servers()
    gateway = json.loads(configs["gateway"])["nginx_config"]
    proxies = {
        "website": configs["website"],
        "gateway": gateway["http_configuration_snippet"],
        "entry": configs["entry"],
        "origin": configs["origin"],
        "office": configs["office"],
    }
    # The gateway also serves pages and files without Django. Its fallback
    # rewrites unknown navigations to /404, which must stay "other".
    routes = json.loads(configs["routes"].removesuffix("#END\n"))["routes"]
    for route in routes:
        path = route["uri"]
        if path not in labels and path != "/*":
            labels[path.replace("*", "file")] = "static"
    # Native nginx rewrites /help and /privacy. The edge serves the
    # verification page, its assets and its own health probe.
    labels.update(
        {
            "/index.html": "static",
            "/verify": "static",
            "/.within.website/file": "static",
            "/_edge_healthz": "health",
        }
    )
    for name, text in proxies.items():
        rules = nginx_map(text, "$uri", "audit_route")
        assert '"route":"$audit_route"' in text, name
        assert rules["default"] == "other", name
        assert mapped(rules, "/api/unknown") == "other", name
        assert mapped(rules, "/404") == "other", name
        assert {path: mapped(rules, path) for path in labels} == labels, name
        assert set(rules.values()) == set(labels.values()) | {"other"}, name

    alloy = read("deploy/charts/observability/files/collector.alloy")
    (allowed,) = re.findall(r'route=~\\"([^"]+)\\"', alloy)
    # Health probes and private API diagnostics are outside defense counts.
    # Unknown requests still contribute when they trigger a defense.
    expected = set(labels.values()) - {"health"} | {"other"}
    assert set(allowed.split("|")) == expected


def test_entry_hides_shared_counters_even_on_local_gateway_errors():
    entry = servers()["entry"]
    for scope in ("Global", "Network"):
        directive = f"proxy_hide_header X-{scope}-RateLimit-Remaining;"
        assert directive in map(str.strip, entry.splitlines())


def test_front_rate_limit_returns_the_wait_in_json():
    front = servers()["office"]
    assert "error_page 429 = @rate_limited;" in map(
        str.strip, front.splitlines()
    )
    handler = front.split("location @rate_limited {", 1)[1]
    body = handler.split("return 429 '", 1)[1].split("'")[0]
    delays = nginx_map(
        front, '"$status:$upstream_http_retry_after"', "vm_retry_after"
    )
    delay = mapped(delays, "429:")
    assert json.loads(body.replace("$vm_retry_after", delay))["error"] == {
        "code": "rate_limited",
        "retry_after_seconds": int(delay),
    }
    assert mapped(delays, "429:30") == '""'
    assert "proxy_intercept_errors off;" in front


def test_upload_refusals_keep_their_status_and_code():
    configs = servers()
    errors = read("deploy/config/public-entry/antibot/errors.conf")
    for name in ("office", "origin", "entry"):
        text = configs[name].replace(
            "include /etc/nginx/antibot-errors.conf;", errors
        )
        for status, code in ((413, "body_limit"), (408, "request_timeout")):
            directive = f"error_page {status} = @{code};"
            assert directive in map(str.strip, text.splitlines()), name
            handler = text.split(f"location @{code} {{", 1)[1]
            body = handler.split(f"return {status} '", 1)[1].split("'")[0]
            assert json.loads(body) == {"error": {"code": code}}
            assert not re.search(rf"error_page [\d ]*\b{status} \d", text)


def test_entry_preserves_gateway_failures_for_turn_recovery():
    errors = read("deploy/config/public-entry/antibot/errors.conf")
    entry = servers()["entry"]
    for status, code in ((502, "bad_gateway"), (504, "gateway_timeout")):
        assert f"error_page {status} = @{code};" in errors
        handler = entry.split(f"location @{code} {{", 1)[1]
        body = handler.split(f"return {status} '", 1)[1].split("'")[0]
        assert json.loads(body) == {"error": {"code": code}}
    assert "error_page 500 503 = @unavailable;" in errors
    for name in ("maintenance_json", "maintenance_html", "unavailable"):
        handler = entry.split(f"location @{name} {{", 1)[1]
        assert "return 503 " in handler.split("\n        }", 1)[0]


def test_gateway_reports_a_lost_upstream_at_both_listeners():
    nginx = json.loads(servers()["gateway"])["nginx_config"]
    tls_server = nginx["http_configuration_snippet"].split("listen ", 2)[2]
    for server in (nginx["http_server_configuration_snippet"], tls_server):
        for status, code in ((502, "bad_gateway"), (504, "gateway_timeout")):
            assert f"error_page {status} = @{code};" in server
            handler = server.split(f"location @{code} {{", 1)[1]
            assert "default_type application/json;" in handler.split("}", 1)[0]
            body = handler.split(f"return {status} '", 1)[1].split("'")[0]
            assert json.loads(body) == {"error": {"code": code}}
        assert "proxy_intercept_errors on;" not in server


def test_gateway_uses_separate_listeners_and_limits_for_each_phase():
    configs = servers()
    website = configs["website"]
    assert "listen 127.0.0.1:8080;" in website
    assert "listen 8081 ssl;" in website
    assert "limit_conn origin_total 48;" in configs["origin"]
    assert (
        "proxy_ssl_verify on;\n            proxy_pass https://$office_edge;"
        in (configs["origin"])
    )
    gateway = json.loads(configs["gateway"])
    assert gateway["apisix"]["node_listen"][0]["port"] == 9080
    listener = gateway["nginx_config"]["http_configuration_snippet"]
    assert "ssl_verify_client on;" in listener
    assert "if ($ssl_client_serial != AA)" in listener
    entry = configs["entry"]
    audit = entry.split("geo $realip_remote_addr $entry_audit_peer {")[1]
    assert "203.0.113.0/25 1;" in audit.split("}", 1)[0]
    assert (
        "set $entry_open '/etc/depositar-public-entry-mode/current/open';"
        in entry
    )
    routes = json.loads(configs["routes"].removesuffix("#END\n"))["routes"]
    home = next(route for route in routes if route["uri"] == "/")
    assert "X-Depositar-Edge-Key" in str(home["plugins"])
    turn = next(route for route in routes if route["uri"] == "/api/turn")
    assert "X-Depositar-Edge-Key" not in str(turn["plugins"])
    for route in routes:
        limits = route["upstream"]["timeout"]
        assert limits["connect"] == 3
        assert limits["send"] == 5
        assert limits["read"] == 128


# The rows of "Limits for the speed": the server, and the zones in which it
# counts one address and everybody.
SPEED_LIMITS = {
    "Machine in front, connections": ("office", "vm_peer", "vm_total"),
    "Machine in front, requests": ("office", "vm_http_rate vm_requests", ""),
    "Machine in front, scripts and styles": (
        "office",
        "vm_file_rate vm_file_requests",
        "vm_file_total",
    ),
    "Listener on the host, connections": ("origin", "", "origin_total"),
    "Browser check, connections": (
        "entry",
        "connections_ip",
        "connections_global",
    ),
    "Browser check, requests": ("entry", "entry_ip", "entry_global"),
    "Browser check, new searches, overviews, conversations and ratings": (
        "entry",
        "expensive_ip",
        "",
    ),
    "Browser check, scripts and styles": (
        "entry",
        "files_ip",
        "files_global file_connections",
    ),
    "Browser check, the catalog file": (
        "entry",
        "catalog_ip catalog_downloads_ip",
        "catalog_downloads",
    ),
}


def zone_numbers(text, zone):
    """Return each number of a zone once, written as in the guide."""
    rates = re.findall(rf"zone={zone}:\S+ rate=(\d+)r/([sm]);", text)
    counts = re.findall(
        rf"limit_(?:req zone={zone} burst=|conn {zone} )(\d+)\b", text
    )
    found = [f"{number} per {unit}" for number, unit in rates]
    found += [f"{int(number):,}" for number in counts]
    assert found, zone
    return [*dict.fromkeys(found)]


def test_the_guide_has_the_speed_limits_of_the_servers():
    configs = servers()
    expected = {
        row: [
            [
                number
                for zone in zones.split()
                for number in zone_numbers(configs[server], zone)
            ]
            for zones in cells
        ]
        for row, (server, *cells) in SPEED_LIMITS.items()
    }
    routes = json.loads(configs["routes"].removesuffix("#END\n"))["routes"]
    limits = [route["plugins"].get("limit-req", {}) for route in routes]
    [quota] = {
        (f"{limit['rate']} per s", str(limit["burst"]))
        for limit in limits
        if limit.get("key") == "http_x_depositar_client_network"
    }
    expected["Quotas (APISIX), requests to the API"] = [[*quota], []]

    page = read("docs/guide/reference/limits.md")
    section = page.split("\n### Limits for the speed\n")[1].split("\n## ")[0]
    lines = re.findall(r"^\|(.+?)\|(.+?)\|(.+)\|$", section, re.M)
    rows = {
        name.strip(): [
            re.findall(r"\d+(?:,\d{3})?(?: per [sm])?", cell) for cell in cells
        ]
        for name, *cells in lines[2:]
    }
    assert rows == expected


def test_the_fallback_link_opens_the_configured_catalog_in_english():
    gateway = {"active.conf": gateway_config.render_cluster_gateway("AA")}
    address = "https://example.org/library?a=1&b=2"
    gateway_config.add_page(
        gateway,
        {
            "language": "en",
            "name": BUILT_IN.name,
            "title": BUILT_IN.title,
            "address": address,
        },
    )
    html = read("web/index.html").replace(
        "<!-- source-catalog -->", BUILT_IN.address
    )
    for old, new in re.findall(
        r"sub_filter '([^']+)' '([^']*)';", gateway["page-settings.conf"]
    ):
        html = html.replace(old, new)
    links = re.findall(r"<a\s+href=\"([^\"]+)\"[^>]*>(.*?)</a>", html, re.S)
    link = dict(links)["https://example.org/library?a=1&amp;b=2"]
    words = re.sub(r"<[^>]+>", "", link).split()
    assert " ".join(words) == "Go to the original catalog ↗"


def test_native_failure_is_json_for_auth_and_the_main_request():
    website = servers()["website"]
    assert "error_page 500 502 = @public_auth_failed;" in website
    handler = website.split("location @public_auth_failed {", 1)[1]
    assert "auth_request off;" in handler
    assert "default_type application/json;" in handler.split("if (", 1)[0]
    body = handler.split("return 502 '", 1)[1].split("'")[0]
    assert json.loads(body) == {"error": {"code": "bad_gateway"}}
    assert "error_page 504 = @gateway_timeout;" in website
    timeout = website.split("location @gateway_timeout {", 1)[1]
    assert "auth_request off;" in timeout
    body = timeout.split("return 504 '", 1)[1].split("'")[0]
    assert json.loads(body) == {"error": {"code": "gateway_timeout"}}


def test_body_limits():
    configs = servers()
    gateway = json.loads(configs["gateway"])["nginx_config"]
    limits = [gateway["http"]["client_max_body_size"]]
    for name in ("website", "entry", "origin", "office"):
        (limit,) = re.findall(r"\bclient_max_body_size (\w+);", configs[name])
        limits.append(limit)
    # nginx's k suffix stands for 1024 bytes. The website also rejects
    # any body on methods that take no JSON.
    for limit in limits:
        assert limit.endswith("k")
        assert int(limit.removesuffix("k")) * 1024 == MAX_BODY_BYTES

    async def check_boundary():
        web = create_app(SETTINGS, FakeUpstream())
        # Stop after body validation, before Django handles a session.
        web.app = json_response({})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(web),
            base_url=ORIGIN,
            headers={
                "Origin": SETTINGS.origin,
                "Content-Type": "application/json",
            },
        ) as client:
            body = b"{}".ljust(MAX_BODY_BYTES)
            for method in ("POST", "PATCH"):
                ok = await client.request(method, "/api/session", content=body)
                assert ok.status_code == 200
                large = await client.request(
                    method, "/api/session", content=body + b" "
                )
                assert large.status_code == 413
            read_only = await client.request(
                "GET", "/api/session", content=b"{}"
            )
            assert read_only.status_code == 400

    asyncio.run(check_boundary())


def test_challenge_methods():
    methods = django_methods(create_app(SETTINGS, FakeUpstream()))
    entry = servers()["entry"]
    routes = nginx_map(entry, '"$request_method:$uri"', "entry_route")
    allow = nginx_map(entry, '"$status:$uri:$upstream_status"', "entry_allow")
    # POST needs a challenge. Access can use an existing guest cookie,
    # and the gateway handles other session methods and refusals.
    for path, allowed in methods.items():
        if not path.startswith("/api/"):
            continue
        for method in ("GET", "HEAD", "POST", "PATCH", "DELETE", "PUT"):
            destination = mapped(routes, method + ":" + path)
            if method == "POST" and method in allowed:
                assert destination == "@search", path
            elif path == "/api/access":
                assert destination == "@access"
            elif allowed == {"POST"}:
                assert destination == "@method_not_allowed", path
                assert mapped(allow, f"405:{path}:") == "POST"
            else:
                assert destination == "@gateway", path
            assert mapped(allow, f"405:{path}:405") == '""'
    # Everybody can read the page of a dataset, also without JavaScript.
    assert mapped(routes, "GET:/dataset/1") == "@gateway"


def test_only_public_assets_can_enter_the_listener_cache():
    layers = servers()
    website = layers["website"]
    cache_policy = nginx_map(
        website, '"$status:$uri"', "website_cache_control"
    )
    for path in ("/api/turn", "/catalog", "/dataset/1", "/assets/page.css"):
        assert mapped(cache_policy, f"200:{path}") == '"no-store"'
    assert "proxy_hide_header Cache-Control;" in website
    key = "$status:$uri:$upstream_http_cache_control:$upstream_http_set_cookie"
    for name, policy in (
        ("entry", "$entry_cache_control"),
        ("origin", "$edge_cache_control"),
    ):
        config = layers[name]
        start = f'map "{key}" {policy} {{'
        assert start in config, name
        mapping = config.split(start, 1)[1].split("}", 1)[0]
        assert 'default "no-store";' in mapping, name
        assert "immutable:$" in mapping, name
        assert f"add_header Cache-Control {policy} always;" in config, name

    vm = layers["office"]
    assert re.findall(r"proxy_ignore_headers ([^;]+);", vm) == ["Vary"]


def test_the_website_strips_untrusted_forwarding_headers():
    website = servers()["website"]
    assert "server_tokens off;" in website
    for name in ("For", "Host", "Proto"):
        assert f'proxy_set_header X-Forwarded-{name} "";' in website


class TimeoutTests(unittest.TestCase):
    """A server waits longer than the one behind it.

    Otherwise it gives up first, and the visitor gets its general error
    instead of the reply that knows the reason.
    """

    def assert_ordered(self, *limits):
        """Each limit is shorter than the next one."""
        self.assertEqual(limits, tuple(sorted(set(limits))))

    def test_a_turn(self):
        waits = {
            name: values(PROXY_READ, text) for name, text in servers().items()
        }
        for inner, outer in pairwise(waits.values()):
            self.assertLess(max(inner), min(outer))
        browser = values(
            r"REQUEST_TIMEOUT_MS = (\d+)_000", read("web/src/api/http.ts")
        )
        self.assert_ordered(
            SEARCH_WAIT_SECONDS,
            TURN_DEADLINE_S,
            TURN_TIMEOUT - READ_MARGIN_SECONDS,
            TURN_TIMEOUT,
            min(waits["website"]),
        )
        # The office only passes on what the entry answers in time.
        entry = max(waits["entry"])
        self.assert_ordered(max(waits["office"]), *browser, TURN_LEASE_SECONDS)
        self.assertLessEqual(
            entry,
            *values(r"worker_shutdown_timeout (\d+)s;", servers()["website"]),
        )

    def test_an_overview(self):
        browser = values(
            r"overviewBudgetMs = (\d+)_000;",
            read("web/src/search/overview.ts"),
        )
        self.assert_ordered(
            OVERVIEW_DEADLINE_S,
            OVERVIEW_TIMEOUT - READ_MARGIN_SECONDS,
            OVERVIEW_TIMEOUT,
            OVERVIEW_WAIT_SECONDS + OVERVIEW_TIMEOUT,
            *browser,
            min(values(PROXY_READ, servers()["website"])),
        )
        self.assertEqual((OVERVIEW_BUDGET,), tuple(browser))

    def test_readiness(self):
        cluster = SimpleNamespace(key="fixture", deadline=math.inf)
        with (
            patch.object(refresh_cluster, "UrllibTransport") as transport,
            self.assertRaises(TimeoutError),
        ):
            send = transport.return_value.send
            send.side_effect = TimeoutError
            refresh_cluster.Cluster.api_get(cluster, "192.0.2.7", "/readyz")
        self.assertLess(
            readiness.WAIT_SECONDS + readiness.BACKEND_SECONDS,
            send.call_args.kwargs["timeout"],
        )

    def test_a_download(self):
        """A slow visitor blocks each server in turn, the outermost first."""
        sends = [
            values(CATALOG_SEND, text)
            for name, text in servers().items()
            if name != "routes"
        ]
        for inner, outer in pairwise(sends):
            self.assertGreaterEqual(min(inner), max(outer))


class ErrorCodeTests(unittest.TestCase):
    def test_the_page_lists_each_code_of_the_servers_before_the_website(self):
        quota = read(
            "src/depositarai/operations/deployment/public_entry/"
            "quota_response.lua"
        )
        codes = {
            *re.findall(r'"code": ?"(\w+)"', "".join(servers().values())),
            *re.findall(r'"(\w+_quota_exceeded)"', quota),
            # The gateway sends this instead of pool_quota_exceeded after
            # 2027-03-31. Pages must know it before that.
            "network_quota_exceeded",
        }
        page = re.findall(r'\n  \| "(\w+)"', read("web/src/api/errors.ts"))
        self.assertEqual(codes - set(get_args(ErrorCode)), set(page))
