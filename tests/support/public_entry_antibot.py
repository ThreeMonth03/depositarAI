"""Compose services for disposable browser challenge tests."""

import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

from depositarai.operations.deployment import tls
from depositarai.operations.deployment.public_entry.antibot import (
    render_challenge_assets,
)
from depositarai.operations.deployment.public_entry.identity import (
    CHALLENGE_HOURS,
)
from depositarai.operations.image_recipes import ANUBIS_IMAGE, NGINX_BASE
from depositarai.operations.shared.container_logging import logging_config
from tests.support import public_entry_modes as modes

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
        from depositarai.operations.deployment.public_entry.profile import (
            native_gateway_network,
        )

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


def _compose_antibot(config, origin, signing_key, *, uid, gid):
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
                        "CMD",
                        "wget",
                        "-q",
                        "-O",
                        "/dev/null",
                        f"--header=Host: {origin.netloc}",
                        "http://127.0.0.1:8080/_edge_healthz",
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
