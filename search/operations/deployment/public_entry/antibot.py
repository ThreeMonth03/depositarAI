"""Browser challenges before the public gateway; no runtime mutation.

The HTTP entry rejects missing challenges as JSON on expensive APIs. Only GET
/verify renders HTML; successful verification returns home, never replays a
POST.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

from search.operations.deployment import edge_tls_assets, tls
from search.operations.image_recipes import NGINX_BASE
from search.operations.shared.container_logging import logging_config

from .identity import CHALLENGE_HOURS
from .policy import MAINTENANCE_CODE, MAINTENANCE_MARKER, MODE_OPEN_FILE

ANUBIS_IMAGE = (
    "ghcr.io/techarohq/anubis:v1.29.0@sha256:"
    "cb7de96564da9b3f9de363af9f931ac7cb4cbc02243befc58387e31745b96e27"
)
ASSET_ROOT = (
    Path(__file__).resolve().parents[4] / "deploy/config/public-entry/antibot"
)
NETWORK = "antibot-gateway"
INGRESS = "public-ingress"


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


def _replace_directive(nginx, old, new, *, required=True):
    if required and nginx.count(old) != 1:
        raise ValueError("k3s_asset_contract_changed")
    return nginx.replace(old, new)


def _mtls_gateway(nginx, host, *, required):
    # Anubis listens within the edge sandbox.
    nginx = nginx.replace("http://antibot:8923", "http://127.0.0.1:8923")
    # Authenticate both ends of the hop to APISIX.
    mount = tls.MOUNT_ROOT
    nginx = _replace_directive(
        nginx,
        "set $gateway http://public-entry:9080;",
        f"""set $gateway https://{host}:9443;
        proxy_ssl_certificate {mount}/public-edge.pem;
        proxy_ssl_certificate_key {mount}/public-edge.key;
        proxy_ssl_trusted_certificate {mount}/ca.pem;
        proxy_ssl_name public-entry;
        proxy_ssl_server_name on;
        proxy_ssl_verify on;""",
        required=required,
    )
    return _replace_directive(
        nginx,
        "public-entry:9443 $http_authorization;",
        f"{host}:9443 $http_authorization;",
        required=required,
    )


def _abuse_assets(networks):
    base = (edge_tls_assets.ASSETS / edge_tls_assets.ABUSE_SCRIPT).read_text(
        encoding="utf-8"
    )
    policy = (ASSET_ROOT / "abuse-control.js").read_text(encoding="utf-8")
    source = (
        base.removesuffix("export default { source };\n")
        + policy
        + "\nexport default { source, blocked, record, sampled, subject, "
        "publishCounts };\n"
    )
    template = (ASSET_ROOT / "abuse-control.conf.template").read_text(
        encoding="utf-8"
    )
    for cidr in networks:
        if "%" in cidr:
            raise ValueError("public_entry_abuse_allowlist")
        ipaddress.ip_network(cidr, strict=True)
    allow = "\n".join(f"        {cidr} 1;" for cidr in networks)
    # Include the code digest in a route asset checked by gateway preflight.
    rendered = template.replace(
        "@@POLICY_DIGEST@@", hashlib.sha256(source.encode()).hexdigest()
    ).replace("@@ABUSE_ALLOWLIST@@", allow)
    return source, rendered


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
    return _compose_antibot(config, origin, signing_key, uid=uid, gid=gid)


def render_antibot_assets(config):
    """Render the challenge policy for a validated edge profile."""
    proxy_sources = config.trusted_proxy_cidrs
    audit_peer = None
    if subnet := getattr(config, "edge_tls_subnet", None):
        from search.operations.config import native_gateway_network

        audit_peer = f"{native_gateway_network(subnet)[2]}/32"
        proxy_sources = (audit_peer,)
    return render_challenge_assets(
        config.public_origin,
        proxy_sources,
        audit_peer=audit_peer,
        abuse_allowlist=getattr(config, "abuse_allowlist", None) or (),
        observability_access=getattr(config, "observability_access", False),
        mode_enabled=bool(getattr(config, "tightened_quotas", None)),
        mtls_gateway=(
            "public-entry"
            if getattr(config, "native_gateway_tls", None) is not None
            else None
        ),
    )


def render_challenge_assets(
    public_origin,
    proxy_sources,
    *,
    audit_peer=None,
    abuse_allowlist=(),
    observability_access=False,
    mode_enabled=False,
    mtls_gateway=None,
    dns_resolver=None,
    listen_address=None,
):
    """Render Anubis and edge policy for the supplied ingress transport."""
    origin = urlsplit(public_origin)
    if audit_peer is not None:
        ipaddress.ip_network(audit_peer, strict=True)
    for cidr in proxy_sources:
        # Never interpolate unparsed configuration into nginx directives.
        ipaddress.ip_network(cidr, strict=True)
    trusted = "\n".join(
        "    set_real_ip_from " + cidr + ";" for cidr in proxy_sources
    )
    template = (ASSET_ROOT / "nginx.conf.template").read_text(encoding="utf-8")
    abuse_source, abuse_config = _abuse_assets(abuse_allowlist)
    for key, value in {
        "HOST": origin.hostname,
        "AUTHORITY": origin.netloc,
        "PORT": str(origin.port or 443),
        "TRUSTED_PROXIES": trusted,
        "AUDIT_PEER": f"        {audit_peer} 1;" if audit_peer else "",
        "ABUSE": (edge_tls_assets.ASSETS / "abuse.conf")
        .read_text(encoding="utf-8")
        .replace("@ABUSE_SCRIPT@", "/etc/nginx/abuse.js"),
        "ABUSE_CONTROL": abuse_config,
        "ACCESS_LOG": (
            "    access_log /dev/stdout abuse_traffic if=$abuse_keep;"
            if observability_access
            else ""
        ),
        "MODE_OPEN": MODE_OPEN_FILE if mode_enabled else "",
        "MAINTENANCE_CODE": MAINTENANCE_CODE,
        "MAINTENANCE_MARKER": MAINTENANCE_MARKER.decode("ascii"),
    }.items():
        template = template.replace("@@" + key + "@@", value)
    policy = (ASSET_ROOT / "policy.json").read_text(encoding="utf-8")
    # Older operators compare the rendered nginx config during prepare-gateway.
    # Bind the policy to that asset so they also detect policy-only changes.
    policy_hash = hashlib.sha256(policy.encode("utf-8")).hexdigest()
    template = f"# Anubis policy SHA-256: {policy_hash}\n{template}"
    if mtls_gateway is not None:
        template = _mtls_gateway(
            template, mtls_gateway, required=dns_resolver is not None
        )
    if dns_resolver is not None:
        template = _replace_directive(
            template, "resolver 127.0.0.11 ", f"resolver {dns_resolver} "
        )
    if listen_address is not None:
        template = _replace_directive(
            template, "listen 8080;", f"listen {listen_address}:8080;"
        )
    return {
        "antibot-nginx.conf": template,
        "antibot-errors.conf": (ASSET_ROOT / "errors.conf").read_text(
            encoding="utf-8"
        ),
        "antibot-request.js": (ASSET_ROOT / "request.js").read_text(
            encoding="utf-8"
        ),
        "antibot-policy.yaml": policy,
        "abuse.js": abuse_source,
    }


def _compose_antibot(config, origin, signing_key, *, uid, gid):
    from . import modes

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
        "logging": logging_config(),
        "networks": [NETWORK],
    }
    result = {
        "assets": render_antibot_assets(config),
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
                        root / "antibot-request.js",
                        "/etc/nginx/antibot-request.js",
                    ),
                    _mount(root / "abuse.js", "/etc/nginx/abuse.js"),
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
                "ulimits": {"core": 0},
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
                    # Error-level records can carry raw request attributes.
                    "SLOG_LEVEL": "ERROR+1",
                    "METRICS_BIND": ":9090",
                    "GOMAXPROCS": "1",
                },
                "volumes": [
                    _mount(
                        root / "antibot-policy.yaml",
                        "/run/antibot/policy.yaml",
                    ),
                    _mount(signing_key, "/run/secrets/antibot-signing-key"),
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
    return result
