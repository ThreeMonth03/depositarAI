"""Render gateway, APISIX and challenge assets shared by deployments."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from html import escape
from typing import Any
from urllib.parse import urlsplit

from depositarai.operations.deployment import tls
from depositarai.operations.deployment.proxy_tls_config import (
    html_value,
    with_audit_routes,
)
from depositarai.operations.deployment.public_entry import redis_disk
from depositarai.operations.deployment.public_entry.identity import (
    identity_lua,
    render_identity_policy,
)
from depositarai.operations.deployment.public_entry.policy import (
    FILE_LIMIT,
    PAGE_LIMIT,
    POST_ONLY_APIS,
)
from depositarai.operations.deployment.public_entry.quota import (
    lua_source,
    render_counter,
    render_quota_selection,
    render_refund,
)
from depositarai.operations.shared.paths import repository_root
from depositarai.site import BUILT_IN

from .public_entry.policy import EntryQuotas

ASSETS = repository_root() / "deploy/config/public-entry"
PUBLIC_GATEWAY_PORT = 8081
APISIX_TLS_PORT = 9443
# Request rate per source network on the anonymous API routes. A network is
# a whole /24 or /48 site, so it gets more room than one address does.
NETWORK_RATE = {"rate": 10, "burst": 40}
# A rolling k3s web-nginx Pod drains for at most this long after SIGQUIT,
# within its grace period. Without a bound, only SIGKILL ends the drain.
DRAIN_SECONDS = 130


def render_cluster_gateway(apisix_serial: str):
    """Render the k3s gateway with the private UI and public TLS listener."""
    private = """    server {
        listen 127.0.0.1:8080;
        include /etc/nginx/website-private.conf;
    }"""
    public = _mtls_gateway_server(str(PUBLIC_GATEWAY_PORT), apisix_serial)
    return f"worker_shutdown_timeout {DRAIN_SECONDS}s;\n" + _gateway_config(
        "web:8000", private, public
    )


def _logo(filters: dict[str, str], url: str, size: int):
    filters["<head>"] = (
        f'<link rel="icon" type="image/png" href="{url}">'
        f'<link rel="apple-touch-icon" href="{url}">'
    )
    filters['rel="icon"'] = "data-default-icon"
    filters["social-preview.png"] = url.removeprefix("/")
    filters["summary_large_image"] = "summary"
    for dimension in (1200, 630):
        filters[f'content="{dimension}"'] = f'content="{size}"'
    return "".join(
        f"        location = {path} {{\n"
        "            types {}\n"
        "            default_type image/png;\n"
        "            disable_symlinks off;\n"
        "            alias /etc/nginx/k3s/logo.png;\n"
        "        }\n"
        for path in (url, "/favicon.ico")
    )


def _settings(page: Mapping[str, Any]):
    """Give each value its own nginx argument, even within a list."""
    fields = {
        key: page[key]
        for key in ("title", "address", "language", "logo", "map")
        if key in page
    }
    for key in ("name", "description"):
        for language, text in page.get(key, {}).items():
            fields[f"{key}.{language}"] = text
    for key in ("examples", "help_lines"):
        if key in page and not page[key]:
            fields[key] = []
    for index, item in enumerate(page.get("examples", [])):
        for language, text in item.items():
            fields[f"examples.{index}.{language}"] = text
    for index, line in enumerate(page.get("help_lines", [])):
        fields[f"help_lines.{index}.number"] = line["number"]
        for language, text in line["name"].items():
            fields[f"help_lines.{index}.name.{language}"] = text
    english = page.get("language") == "en"
    return {
        f"<!-- site:{key} -->": (
            f'<meta name="site" data-key="{key}" '
            f'content="{html_value(json.dumps(value, ensure_ascii=english))}">'
        )
        for key, value in fields.items()
    }


def _english(filters: dict[str, str], page: Mapping[str, Any]):
    filters['<html lang="zh-TW">'] = '<html lang="en">'
    filters['content="zh_TW"'] = 'content="en_US"'
    filters['content="en_US"'] = 'content="zh_TW"'
    filters["標誌"] = "logo"
    filters['<div lang="en">'] = "<div>"
    filters["找不到頁面"] = "Page not found"
    filters[
        '<p>請確認網址，或<a href="/">返回 depositar AI 首頁</a>。</p>'
    ] = ""
    filters["<p>頁面沒有完整載入，可能是同時連線的人太多。</p>"] = ""
    filters['<a href="">重新載入</a>'] = ""
    filters['<span lang="zh-TW">前往原始的資料集目錄</span>'] = ""
    filters["<p>這個網站需要 JavaScript，請在瀏覽器開啟後重新載入。</p>"] = ""
    site = page["name"]["en"]
    filters["從一句話開始，透過搜尋與追問探索資料集。"] = html_value(
        f"Explore {site} datasets by asking a question and following up."
    )


def search_description(page: Mapping[str, Any]):
    """Describe the search box, keeping the question in the browser."""
    # OpenSearch 1.1 limits ShortName to 16 characters. Keep the full name
    # in LongName. The visitor's words belong only in the fragment.
    title = page["title"]
    short = escape(title[:16].rstrip())
    name = escape(title)
    language = escape(page.get("language", "zh-TW"))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">
  <ShortName>{short}</ShortName>
  <LongName>{name}</LongName>
  <Description>{name}</Description>
  <Language>{language}</Language>
  <InputEncoding>UTF-8</InputEncoding>
  <Url type="text/html"
       template="https://depositarai.test/#q={{searchTerms}}"/>
</OpenSearchDescription>
"""


def add_page(gateway: dict[str, str], page: Mapping[str, Any]):
    """Apply the same substitutions at both website listeners."""
    gateway["opensearch.xml"] = search_description(page)
    if page == {
        "title": BUILT_IN.title,
        "name": BUILT_IN.name,
        "address": BUILT_IN.address,
    }:
        return
    filters = _settings(page)
    filters[f'href="{BUILT_IN.address}"'] = (
        f'href="{html_value(page["address"])}"'
    )
    filters[BUILT_IN.title] = html_value(page["title"])
    language = page.get("language", "zh-TW")
    if language == "en":
        _english(filters, page)
    if "contact" in page:
        security = repository_root() / "web/public/.well-known/security.txt"
        contact = security.read_text().splitlines()[0]
        filters[contact] = (
            f"Contact: {page['contact']}" if page["contact"] else ""
        )
    if description := page.get("description"):
        old = "從一句話開始，透過搜尋與追問探索資料集。"
        filters[old] = html_value(
            description["en" if language == "en" else "zh"]
        )
    logo = _logo(filters, page["logo"], page["size"]) if "logo" in page else ""
    # A location with its own sub_filter stops inheriting the server rules.
    # Both such locations include this same optional file.
    gateway["page-settings.conf"] = "".join(
        f"        sub_filter '{key}' '{value}';\n"
        for key, value in filters.items()
    )
    rules = "        include /etc/nginx/k3s/page-*.conf;\n"
    rules += logo
    nginx = gateway["active.conf"]
    for listener in ("website-private", "public-website"):
        include = f"include /etc/nginx/{listener}.conf;"
        nginx = nginx.replace(include, include + "\n" + rules)
    gateway["active.conf"] = nginx


def _mtls_gateway_server(listener: str, serial: str):
    if not re.fullmatch(r"[0-9A-F]{2,40}", serial):
        raise ValueError("native_public_contract_changed")
    mount = tls.MOUNT_ROOT
    return f"""    server {{
        listen {listener} ssl;
        ssl_protocols TLSv1.2 TLSv1.3;
        ssl_certificate {mount}/native-gateway.pem;
        ssl_certificate_key {mount}/native-gateway.key;
        ssl_client_certificate {mount}/ca.pem;
        ssl_verify_client on;
        if ($ssl_client_serial != {serial}) {{ return 403; }}
        include /etc/nginx/public-website.conf;
    }}
    server {{
        listen 127.0.0.1:{PUBLIC_GATEWAY_PORT};
        location = /_depositar_check {{
            proxy_pass http://website/_depositar_public/v1/auth;
            proxy_set_header Host $http_host;
        }}
        location / {{ return 404; }}
    }}
"""


def _gateway_config(upstream: str, private: str, public: str):
    return f"""worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr crit;
events {{ worker_connections 128; }}
http {{
    include /etc/nginx/http.conf;
    upstream website {{
        zone website 64k;
        server {upstream};
        keepalive 4;
    }}
{private}
{public}}}
"""


def asset_json(value: Mapping[str, Any]):
    return (
        json.dumps(
            value, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False
        )
        + "\n"
    )


def _sanitize(
    public_origin: str,
    *,
    gateway_tls: bool,
    api: bool = False,
    mutating: bool = False,
    cookie_auth: bool = False,
    turn: bool = False,
):
    """Validate boundary inputs and stash the search-session bearer."""
    authority = urlsplit(public_origin).netloc
    return (
        """return function(conf, ctx)
 local core = require('apisix.core')
 local h, err = ngx.req.get_headers(64)
 if err then return 400, {error={code='invalid_request'}} end
 for _, name in ipairs({'host','origin','authorization',"""
        """'content-length','content-type'}) do
  if type(h[name]) == 'table' then return 400, """
        """{error={code='invalid_request'}} end
 end
 if type(h.host) ~= 'string' or string.lower(h.host) ~= %s then
  return 421, {error={code='host_denied'}}
 end
 %s
 %s
 if h.cookie ~= nil and type(h.cookie) ~= 'string' then
  return 400, {error={code='invalid_request'}}
 end
 ctx.depositar_authorization = h.authorization
 -- Only the challenge edge sets this; the identity adapter alone reads it.
 ctx.depositar_challenge = h['x-depositar-challenge']
 for name in pairs(h) do
  if string.sub(name, 1, 12) == 'x-depositar-' then
   core.request.set_header(ctx, name, nil)
  end
 end
 for _, name in ipairs({'Authorization','X-ID-Token','X-Raw-ID-Token',"""
        """'X-Userinfo','X-Access-Token',
  'X-Refresh-Token','Forwarded','X-Forwarded-Host','X-Forwarded-Proto',
  'X-Forwarded-Port','X-Forwarded-For','X-Real-IP'}) do
  core.request.set_header(ctx, name, nil)
 end
 core.request.set_header(ctx, 'X-Forwarded-Proto', 'https')
 core.request.set_header(ctx, 'X-Forwarded-Host', %s)
 core.request.set_header(ctx, 'X-Forwarded-Port', %s)
 %s%s%s
end"""
    ) % (
        json.dumps(authority),
        "if ngx.var.args then return 400, {error={code='invalid_request'}} end"
        if api
        else "",
        (
            "if h.origin ~= "
            + json.dumps(public_origin)
            + " then return 403, {error={code='origin_denied'}} end"
        )
        if mutating
        else (
            "if h.origin and h.origin ~= "
            + json.dumps(public_origin)
            + " then return 403, {error={code='origin_denied'}} end"
        )
        if api
        else "",
        json.dumps(authority),
        json.dumps(str(urlsplit(public_origin).port or 443)),
        "" if cookie_auth else "core.request.set_header(ctx, 'Cookie', nil)",
        (
            "\n core.request.set_header(ctx, 'X-Depositar-Edge-Key', "
            "os.getenv('DEPOSITAR_EDGE_KEY'))"
            if gateway_tls and not cookie_auth
            else ""
        ),
        (
            "\n ctx.depositar_observe_turn = true"
            "\n core.request.set_header(ctx, 'X-Depositar-Observe-Turn', '1')"
            if turn
            else ""
        ),
    )


def _apisix_start(gateway_tls: bool):
    generation = ""
    if gateway_tls:
        generation = (
            'digest=$(printf "%s" "$DEPOSITAR_EDGE_KEY" | sha256sum)\n'
            'export DEPOSITAR_EDGE_KEY_SHA256="${digest%% *}"\n'
        )
    template = (ASSETS / "apisix-start.sh").read_text(encoding="utf-8")
    return template.replace("# @NATIVE_GENERATION@\n", generation)


REDIS_CONFIG = redis_disk.CONFIG


def _request_limit(authenticated: bool, versioned_assets: bool):
    # Every address of an IPv6 /48 is one place to the quota, so the
    # guest-only API limits that place, not each address.
    if authenticated:
        return {**NETWORK_RATE, "key": "http_x_depositar_client_network"}
    limit = FILE_LIMIT if versioned_assets else PAGE_LIMIT
    return {**limit, "key": "remote_addr"}


def render_policy_routes(
    quotas: EntryQuotas,
    *,
    public_origin: str,
    trusted_networks: Sequence[str],
    website: str,
    gateway_tls: bool,
):
    """Render the public route policy for an explicit gateway and peers."""
    origin_host = urlsplit(public_origin).hostname
    upstream = {
        "type": "roundrobin",
        "nodes": {website: 1},
        "pass_host": "rewrite",
        "upstream_host": urlsplit(public_origin).netloc,
        "timeout": {"connect": 3, "send": 5, "read": 128},
        # Retire idle connections before the frontend's 5s keepalive timeout.
        "keepalive_pool": {"idle_timeout": 4},
        "scheme": "https" if gateway_tls else "http",
    }
    routes = []

    def route(
        identifier: str,
        uri: str,
        methods: list[str],
        *,
        api: bool = False,
        authenticated: bool = False,
        session: bool = False,
        turn: bool = False,
        versioned_assets: bool = False,
    ):
        plugins = {
            "serverless-pre-function": {
                "phase": "rewrite",
                "functions": [
                    _sanitize(
                        public_origin,
                        gateway_tls=gateway_tls,
                        api=api,
                        mutating=api and methods != ["GET"],
                        cookie_auth=authenticated,
                        turn=turn,
                    )
                ],
            },
            "limit-req": {
                **_request_limit(authenticated, versioned_assets),
                "nodelay": True,
                "allow_degradation": False,
                "rejected_code": 429,
                "_meta": {
                    "error_response": {"error": {"code": "rate_limited"}}
                },
            },
            "response-rewrite": {
                "headers": {
                    "set": {
                        **(
                            {}
                            if versioned_assets
                            else {"Cache-Control": "no-store"}
                        ),
                        "Referrer-Policy": "no-referrer",
                        "X-Content-Type-Options": "nosniff",
                        "X-Frame-Options": "DENY",
                    }
                }
            },
        }
        if authenticated:
            identity = [
                render_identity_policy(quotas, public_origin, trusted_networks)
            ]
            if quotas.tightened_quotas:
                identity.append(
                    render_quota_selection(
                        quotas.tightened_quotas, session=session, turn=turn
                    )
                )
            plugins["serverless-post-function"] = {
                "phase": "rewrite",
                "functions": identity,
            }
        if turn or session:
            # Run before limit-count on routes that spend quota.
            plugins["limit-req"]["_meta"]["priority"] = 1003
            plugins["limit-count"] = render_counter(quotas, session=session)
            plugins["depositar-quota-response"] = {"translate": turn}
            plugins["depositar-quota-refund"] = render_refund(
                quotas, session=session
            )
        routes.append(
            {
                "id": identifier,
                "uri": uri,
                "methods": methods,
                "host": origin_host,
                "plugins": plugins,
                "upstream": upstream,
            }
        )

    route("public-home", "/", ["GET", "HEAD"])
    route("public-help", "/help", ["GET", "HEAD"])
    route("public-privacy", "/privacy", ["GET", "HEAD"])
    route("public-trace-policy", "/trace-policy.json", ["GET"], api=True)
    route("public-assets", "/assets/*", ["GET", "HEAD"], versioned_assets=True)
    route("public-favicon", "/favicon.ico", ["GET", "HEAD"])
    route("public-opensearch", "/opensearch.xml", ["GET", "HEAD"])
    route("public-robots", "/robots.txt", ["GET", "HEAD"])
    route("public-security", "/.well-known/security.txt", ["GET", "HEAD"])
    route("public-social-preview", "/social-preview.png", ["GET", "HEAD"])
    route("public-catalog-page", "/catalog", ["GET", "HEAD"])
    route("public-dataset", "/dataset/*", ["GET", "HEAD"])
    route(
        "public-catalog-guide",
        "/skills/ckan-catalog/SKILL.md",
        ["GET", "HEAD"],
    )
    route(
        "public-catalog-program",
        "/skills/ckan-catalog/catalog.py",
        ["GET", "HEAD"],
    )
    route("public-catalog", "/catalog.sqlite.gz", ["GET", "HEAD"])
    route("public-health", "/healthz", ["GET"])
    route("access", "/api/access", ["GET"], api=True, authenticated=True)
    route(
        "session-create",
        "/api/session",
        ["POST"],
        api=True,
        authenticated=True,
        session=True,
    )
    for name, uri, method in (
        ("session-status", "session", "GET"),
        ("session-withdraw", "session", "PATCH"),
        ("session-delete", "session", "DELETE"),
    ):
        route(name, f"/api/{uri}", [method], api=True, authenticated=True)
    # The website allows one overview per committed turn, so the turn quota
    # also bounds overviews.
    for name in POST_ONLY_APIS:
        route(
            name,
            f"/api/{name}",
            ["POST"],
            api=True,
            authenticated=True,
            turn=name == "turn",
        )
    # Preserve the gateway response for unknown API and infrastructure URLs.
    # Browser navigations can only be forwarded to the fixed 404 handler.
    route("public-not-found", "/*", ["GET", "HEAD"])
    fallback = routes[-1]
    fallback["priority"] = -1
    fallback["vars"] = [
        ["http_accept", "~~", "text/html"],
        ["uri", "~~", r"^/(?!(?:api|v1)(?:/|$)|[._])"],
    ]
    fallback["plugins"]["proxy-rewrite"] = {"uri": "/404"}
    return routes


APISIX_AUDIT_HTTP = r"""
lua_shared_dict depositar_audit_keys 32k;
lua_shared_dict depositar_audit_samples 1m;
lua_shared_dict depositar_audit_budget 32k;
lua_shared_dict depositar_defense_counts 32k;
map $depositar_audit_sample $audit_keep {
    0 0;
    default 1;
}
map $depositar_audit_id $audit_id {
    default $depositar_audit_id;
    "" $request_id;
}
map "$depositar_audit_event:$status" $audit_event {
    default $depositar_audit_event;
    ~^:4 deny;
    ~^:5 unavailable;
    ~^: request;
}
@AUDIT_ROUTES@
map $upstream_status $audit_tls_rejection {
    "" 1;
    default 0;
}
map $status $audit_status {
    default null;
    ~^[1-9][0-9][0-9]$ $status;
}
map $request_time $audit_duration_ms {
    default 0;
    ~^([1-9][0-9]*)\.([0-9]+)$ $1$2;
    ~^0\.0*([1-9][0-9]*)$ $1;
}
map "$audit_id:$upstream_http_x_request_id" $audit_upstream_id {
    default "";
    "~^([0-9a-f]{32}):\1$" "";
    "~^[0-9a-f]{32}:([0-9a-f]{32})$" $1;
}
log_format depositar_abuse escape=json
    '{"event":"$audit_event","request_id":"$audit_id",'
    '"route":"$audit_route","source":"$depositar_audit_source",'
    '"status":$audit_status,"duration_ms":$audit_duration_ms,'
    '"upstream_request_id":"$audit_upstream_id",'
    '"sample_count":"$depositar_audit_sample"}';
"""
# Both listeners can lose their upstream before it sends any headers.
APISIX_UPSTREAM_ERRORS = """
error_page 502 = @bad_gateway;
error_page 504 = @gateway_timeout;
location @bad_gateway {
    default_type application/json;
    return 502 '{"error":{"code":"bad_gateway"}}';
}
location @gateway_timeout {
    default_type application/json;
    return 504 '{"error":{"code":"gateway_timeout"}}';
}
"""
APISIX_AUDIT_SERVER = """
set $depositar_audit_id "";
set $depositar_audit_event "";
set $depositar_audit_source "";
set $depositar_audit_sample "";
access_log /dev/stdout depositar_abuse if=$audit_keep;
"""


def _apisix_tls(
    apisix: dict[str, Any], edge_peer: str, serial: str, listener: str
):
    mount = tls.MOUNT_ROOT
    nginx = apisix["nginx_config"]
    apisix["apisix"]["node_listen"] = [{"ip": "127.0.0.1", "port": 9080}]
    nginx["envs"].append("DEPOSITAR_EDGE_KEY_SHA256")
    if edge_peer != "127.0.0.1":
        nginx["http"]["real_ip_from"].append("127.0.0.1")
    # Keep TLS termination in a separate nginx server. The APISIX access
    # phase expects HTTPS requests to have matched an APISIX SSL object.
    nginx["http_configuration_snippet"] += f"""
geo $realip_remote_addr $audit_native_edge {{
    default 0;
    {edge_peer}/32 1;
}}
server {{
    listen 127.0.0.1:9081;
    location = / {{
        content_by_lua_block {{
            ngx.say(os.getenv("DEPOSITAR_EDGE_KEY_SHA256"))
        }}
    }}
}}
server {{
    listen {listener} ssl;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_certificate {mount}/public-entry.pem;
    ssl_certificate_key {mount}/public-entry.key;
    ssl_client_certificate {mount}/ca.pem;
    ssl_verify_client on;
    set $depositar_audit_sample "";
    access_log /dev/stdout depositar_abuse if=$audit_tls_rejection;
    {APISIX_UPSTREAM_ERRORS}
    if ($audit_native_edge = 0) {{ return 403; }}
    if ($ssl_client_serial != {serial}) {{ return 403; }}
    location / {{
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_connect_timeout 3s;
        proxy_send_timeout 5s;
        proxy_read_timeout 129s;
        proxy_buffering off;
        proxy_pass http://127.0.0.1:9080;
        location = /catalog.sqlite.gz {{
            send_timeout 60s;
            proxy_pass http://127.0.0.1:9080;
        }}
    }}
}}
"""
    # APISIX has one location for all routes. It answers only the server above,
    # which still ends a stalled answer after five seconds, except for the
    # catalog file.
    nginx["http_server_location_configuration_snippet"] = f"""
send_timeout 60s;
proxy_ssl_certificate {mount}/public-entry.pem;
proxy_ssl_certificate_key {mount}/public-entry.key;
proxy_ssl_trusted_certificate {mount}/ca.pem;
proxy_ssl_name native-gateway;
proxy_ssl_server_name on;
proxy_ssl_verify on;
"""


def render_apisix_config(
    routes: Sequence[Mapping[str, Any]],
    *,
    edge_peer: str,
    tls_client_serial: str | None = None,
    tls_address: str | None = None,
    dns: str | None = None,
):
    """Render APISIX settings from its ordered routes and ingress peers."""
    apisix_config = {
        "apisix": {
            "node_listen": 9080,
            "enable_admin": False,
            "enable_control": False,
            "enable_server_tokens": False,
            "ssl": {"enable": False},
        },
        "deployment": {
            "role": "data_plane",
            "role_data_plane": {"config_provider": "yaml"},
        },
        "plugins": [
            "depositar-abuse",
            "serverless-pre-function",
            "serverless-post-function",
            "limit-count",
            "depositar-quota-response",
            "depositar-quota-refund",
            "limit-req",
            "proxy-rewrite",
            "response-rewrite",
        ],
        "nginx_config": {
            "worker_processes": 1,
            "error_log": "/dev/null",
            "error_log_level": "crit",
            ("http_configuration_snippet"): (
                "client_header_buffer_size 1k;\n"
                "large_client_header_buffers 2 8k;\n"
                "reset_timedout_connection on;\n"
                "client_body_temp_path /tmp/client_body;\n"
                "proxy_temp_path /tmp/proxy;\n"
                "fastcgi_temp_path /tmp/fastcgi;\n"
                "uwsgi_temp_path /tmp/uwsgi;\n"
                "scgi_temp_path /tmp/scgi;\n"
                # A large answer for a slow visitor would fill /tmp.
                "proxy_max_temp_file_size 0;"
                + with_audit_routes(APISIX_AUDIT_HTTP)
            ),
            "http_server_configuration_snippet": (
                APISIX_AUDIT_SERVER + APISIX_UPSTREAM_ERRORS
            ),
            "envs": [
                "DEPOSITAR_EDGE_KEY",
                "DEPOSITAR_REDIS_PASSWORD",
                "DEPOSITAR_GUEST_SESSION_SECRET",
            ],
            "http": {
                "enable_access_log": False,
                "client_max_body_size": "4k",
                "client_header_timeout": "5s",
                "client_body_timeout": "5s",
                "keepalive_timeout": "5s",
                "send_timeout": "5s",
                "real_ip_header": "X-Real-IP",
                "real_ip_recursive": "off",
                "real_ip_from": [edge_peer],
            },
        },
    }
    routes_config = {
        "routes": routes,
        "global_rules": [
            {
                "id": "depositar-abuse",
                "plugins": {
                    "depositar-abuse": {
                        "peer": (
                            "127.0.0.1"
                            if tls_client_serial is not None
                            else edge_peer
                        ),
                    },
                },
            },
        ],
    }
    assets = {
        "apisix.yaml": asset_json(routes_config) + "#END\n",
        "redis.conf": REDIS_CONFIG,
        "apisix-start.sh": _apisix_start(tls_client_serial is not None),
        "redis-start.sh": redis_disk.START,
        "depositar_identity.lua": identity_lua(),
        "depositar-quota-response.lua": lua_source("quota_response.lua"),
        "depositar-quota-refund.lua": lua_source("quota_refund.lua"),
        "depositar-abuse.lua": (ASSETS / "abuse.lua").read_text(
            encoding="utf-8"
        ),
    }
    if tls_client_serial is not None:
        listener = (
            f"{tls_address}:{APISIX_TLS_PORT}"
            if tls_address is not None
            else str(APISIX_TLS_PORT)
        )
        _apisix_tls(apisix_config, edge_peer, tls_client_serial, listener)
    if dns is not None:
        apisix_config["apisix"]["dns_resolver"] = [dns]
    assets["config.yaml"] = asset_json(apisix_config)
    return assets
