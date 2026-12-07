"""Browser challenges before the public gateway; no runtime mutation.

The HTTP entry rejects missing challenges as JSON on expensive APIs. Only GET
/verify renders HTML; successful verification returns home, never replays a
POST.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

from search.operations.deployment import edge_tls_config, tls
from search.operations.deployment.source_bundle import NGINX_BASE
from search.operations.shared.persistent_usage import CHALLENGE_BYTES
from . import modes
from .identity import CHALLENGE_HOURS


ANUBIS_IMAGE = (
    "ghcr.io/techarohq/anubis:v1.28.1@sha256:"
    "1744c03a918160a28b0d2e8c1656de6585f4071b30b4c3b0d51d02282c9b7c25"
)
ASSET_ROOT = (
    Path(__file__).resolve().parents[4] / "deploy/config/public-entry/antibot"
)
NETWORK = "antibot-gateway"
INGRESS = "public-ingress"


def _maintenance(template):
    # Read the selector before dispatching any public request to Anubis.
    return template.replace(
        "http {\n",
        f"""http {{
    map $uri $public_entry_open {{
        volatile;
        /healthz /etc/nginx/nginx.conf;
        /_edge_healthz /etc/nginx/nginx.conf;
        /_entry_maintenance_json /etc/nginx/nginx.conf;
        /_entry_maintenance_html /etc/nginx/nginx.conf;
        default {modes.OPEN_FILE};
    }}
    map $uri $public_entry_maintenance {{
        ~^/api(?:/|$) /_entry_maintenance_json;
        default /_entry_maintenance_html;
    }}
""",
        1,
    ).replace(
        "        location = /_edge_healthz {",
        f"""        error_page 430 = $public_entry_maintenance;
        if (!-f $public_entry_open) {{ return 430; }}

        location = /_entry_maintenance_json {{
            internal;
            default_type application/json;
            return 503 '{{"error":{{"code":"{modes.MAINTENANCE_CODE}"}}}}';
        }}
        location = /_entry_maintenance_html {{
            internal;
            default_type 'text/html; charset=utf-8';
            return 503 '<!doctype html><html lang="zh-Hant">
<meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>搜尋服務維護中</title>
<main {modes.MAINTENANCE_MARKER.decode("ascii")}>
<h1>搜尋服務維護中</h1><p>請稍後重新載入此頁。</p></main></html>';
        }}
        location = /_edge_healthz {{""",
        1,
    )


def pinned_edge(subnet):
    """Return the dynamic range and the edge's fixed address in ``subnet``.

    The gateway trusts the edge's address, which nginx would otherwise
    resolve once at start and keep after the edge restarts elsewhere.
    Other containers draw from the lower half, so the last host address
    stays free for the edge.
    """
    network = ipaddress.ip_network(subnet, strict=True)
    lower = next(network.subnets(prefixlen_diff=1))
    return str(lower), str(network.broadcast_address - 1)


def _mount(source, target, *, read_only=True):
    return {
        "type": "bind",
        "source": str(source),
        "target": target,
        "read_only": read_only,
        "bind": {"create_host_path": False},
    }


def _native_antibot(config, result):
    # The challenge HTTP service listens only inside the edge namespace.
    # The edge derives the challenge header from a successful auth_request.
    edge = result["services"]["public-edge"]
    anubis = result["services"]["antibot"]
    anubis.pop("networks")
    anubis["network_mode"] = "service:public-edge"
    anubis["environment"]["BIND"] = "127.0.0.1:8923"
    anubis["environment"]["POLICY_FNAME"] = "/etc/anubis/policy.yaml"
    anubis["volumes"][0]["target"] = "/etc/anubis/policy.yaml"
    edge["volumes"].extend(
        _mount(config.native_gateway_tls / name, f"{tls.MOUNT_ROOT}/{name}")
        for name in tls.generation_files("public-edge")
    )
    mount = tls.MOUNT_ROOT
    result["assets"]["antibot-nginx.conf"] = (
        result["assets"]["antibot-nginx.conf"]
        .replace("http://antibot:8923", "http://127.0.0.1:8923")
        .replace(
            "set $gateway http://public-entry:9080;",
            f"""set $gateway https://public-entry:9443;
        proxy_ssl_certificate {mount}/public-edge.pem;
        proxy_ssl_certificate_key {mount}/public-edge.key;
        proxy_ssl_trusted_certificate {mount}/ca.pem;
        proxy_ssl_name public-entry;
        proxy_ssl_server_name on;
        proxy_ssl_verify on;""",
        )
    )


def render_antibot(config, *, uid=None, gid=None):
    """Return assets and additions for a validated PublicEntryConfig.

    The caller owns configuration and secret validation. It must apply the
    returned APISIX overrides, stage state_directories with mode 0700 and
    retain the complete asset set in its deployment/upgrade integrity receipt.
    """
    if not getattr(config, "antibot_enabled", False):
        return {
            "assets": {},
            "services": {},
            "networks": {},
            "state_directories": [],
            "entry_service": "public-entry",
            "apisix_overrides": {},
        }
    uid = os.geteuid() if uid is None else uid
    gid = os.getegid() if gid is None else gid
    if any(type(v) is not int or not 1 <= v <= 2**31 - 1 for v in (uid, gid)):
        raise ValueError("public_entry_antibot_operator_invalid")
    signing_key = getattr(config, "antibot_signing_key_file", None)
    if not isinstance(signing_key, Path) or not signing_key.is_absolute():
        raise ValueError("public_entry_antibot_key_required")
    origin = urlsplit(config.public_origin)
    if origin.scheme != "https" or not origin.hostname:
        raise ValueError("public_entry_antibot_origin_invalid")
    proxy_sources = config.trusted_proxy_cidrs
    if subnet := getattr(config, "edge_tls_subnet", None):
        proxy_sources = (f"{edge_tls_config.link_network(subnet)[2]}/32",)
    for cidr in proxy_sources:
        # Never interpolate unparsed configuration into nginx directives.
        ipaddress.ip_network(cidr, strict=True)
    trusted = "\n".join(
        "    set_real_ip_from " + cidr + ";" for cidr in proxy_sources
    )
    template = (ASSET_ROOT / "nginx.conf.template").read_text(encoding="utf-8")
    for key, value in {
        "HOST": origin.hostname,
        "AUTHORITY": origin.netloc,
        "PORT": str(origin.port or 443),
        "TRUSTED_PROXIES": trusted,
    }.items():
        template = template.replace("@@" + key + "@@", value)
    root = config.state_root / "public-entry"
    edge_address = pinned_edge(config.network_subnets[NETWORK])[1]
    runtime = {
        "user": f"{uid}:{gid}",
        "runtime": "runc",
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "restart": "unless-stopped",
        "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
        "logging": {
            "driver": "json-file",
            "options": {"max-size": "5m", "max-file": "2"},
        },
        "networks": [NETWORK],
    }
    result = {
        "assets": {
            "antibot-nginx.conf": template,
            "antibot-errors.conf": (ASSET_ROOT / "errors.conf").read_text(
                encoding="utf-8"
            ),
            "antibot-request-headers.js": (
                ASSET_ROOT / "request-headers.js"
            ).read_text(encoding="utf-8"),
            "antibot-policy.yaml": (ASSET_ROOT / "policy.json").read_text(
                encoding="utf-8"
            ),
        },
        "services": {
            "public-edge": {
                **runtime,
                "image": NGINX_BASE,
                "networks": {
                    NETWORK: {"ipv4_address": edge_address},
                    INGRESS: {"gw_priority": 1},
                },
                "entrypoint": ["nginx"],
                "command": ["-g", "daemon off;"],
                "cpus": 0.5,
                "mem_limit": "64m",
                "pids_limit": 32,
                "tmpfs": [
                    f"/tmp:rw,noexec,nosuid,size=16m,uid={uid},gid={gid}"
                ],
                "volumes": [
                    _mount(
                        root / "antibot-nginx.conf", "/etc/nginx/nginx.conf"
                    ),
                    _mount(
                        root / "antibot-errors.conf",
                        "/etc/nginx/antibot-errors.conf",
                    ),
                    _mount(
                        root / "antibot-request-headers.js",
                        "/etc/nginx/antibot-request-headers.js",
                    ),
                ],
                "ports": [
                    {
                        "target": 8080,
                        "published": str(config.loopback_port),
                        "host_ip": "127.0.0.1",
                        "protocol": "tcp",
                    }
                ],
                "healthcheck": {
                    "test": [
                        "CMD-SHELL",
                        "wget -q -O - --header='Host: "
                        + origin.netloc
                        + (
                            "' http://127.0.0.1:8080/_edge_healthz | "
                            'grep -q \'"status":"ok"\''
                        ),
                    ],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 6,
                },
            },
            "antibot": {
                **runtime,
                "image": ANUBIS_IMAGE,
                "cpus": 0.5,
                "mem_limit": "128m",
                "pids_limit": 32,
                "ulimits": {"core": 0, "fsize": CHALLENGE_BYTES},
                "environment": {
                    "NVIDIA_VISIBLE_DEVICES": "void",
                    "BIND": ":8923",
                    "TARGET": " ",
                    "PUBLIC_URL": "",
                    "POLICY_FNAME": "/run/antibot/policy.yaml",
                    ("ED25519_PRIVATE_KEY_HEX_FILE"): (
                        "/run/secrets/antibot-signing-key"
                    ),
                    "COOKIE_EXPIRATION_TIME": f"{CHALLENGE_HOURS}h",
                    "COOKIE_SECURE": "true",
                    "COOKIE_HTTP_ONLY": "true",
                    "COOKIE_SAME_SITE": "Lax",
                    "COOKIE_PARTITIONED": "false",
                    "COOKIE_DYNAMIC_DOMAIN": "false",
                    "JWT_RESTRICTION_HEADER": "X-Real-IP",
                    "REDIRECT_DOMAINS": origin.netloc,
                    "SLOG_LEVEL": "ERROR",
                    "METRICS_BIND": ":9090",
                    "GOMAXPROCS": "1",
                },
                "volumes": [
                    _mount(
                        root / "antibot-policy.yaml",
                        "/run/antibot/policy.yaml",
                    ),
                    _mount(signing_key, "/run/secrets/antibot-signing-key"),
                    _mount(root / "antibot-data", "/data", read_only=False),
                ],
                "healthcheck": {
                    "test": ["CMD", "/ko-app/anubis", "-healthcheck"],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 6,
                },
            },
        },
        # Docker can suppress published ports on an internal-only sandbox.
        # The publishing bridge belongs solely to the edge.
        "networks": {
            NETWORK: {"internal": True},
            INGRESS: {"driver": "bridge", "internal": False},
        },
        "state_directories": ["antibot-data"],
        "entry_service": "public-edge",
        "apisix_overrides": {
            "ports": [],
            "add_networks": [NETWORK],
            "depends_on": {"public-edge": {"condition": "service_healthy"}},
            "real_ip_from": [edge_address],
        },
    }
    if getattr(config, "native_gateway_tls", None) is not None:
        _native_antibot(config, result)
    if getattr(config, "tightened_quotas", None):
        edge = result["services"]["public-edge"]
        edge["volumes"].append(
            _mount(config.state_root / modes.STATE_DIRECTORY, modes.MOUNT)
        )
        result["assets"]["antibot-nginx.conf"] = _maintenance(
            result["assets"]["antibot-nginx.conf"]
        )
    return result
