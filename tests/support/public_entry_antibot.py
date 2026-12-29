"""Compose services for disposable browser challenge tests."""

import ipaddress
import os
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
from scripts.ci.web.web_sessions import bind_mount
from tests.support import public_entry_modes as modes

NETWORK = "antibot-gateway"
INGRESS = "public-ingress"


def generation_files(*peers):
    """Name the files of a certificate generation for these peers."""
    return (tls.CA_CERT,) + tuple(
        name + suffix for name in peers for suffix in (".pem", ".key")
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


def render_antibot(config, *, uid=None, gid=None):
    """Return the files and services of the challenge for this entry."""
    uid = os.geteuid() if uid is None else uid
    gid = os.getegid() if gid is None else gid
    return _compose_antibot(config, uid=uid, gid=gid)


def render_antibot_assets(config):
    """Render the challenge policy for this entry."""
    assets = render_challenge_assets(
        config.public_origin,
        dns_resolver="127.0.0.11",
        abuse_allowlist=getattr(config, "abuse_allowlist", ()),
        observability_access=getattr(config, "observability_access", False),
    )
    # Compose separates APISIX from the edge and uses a test proxy.
    trust = "\n".join(
        f"    set_real_ip_from {cidr};" for cidr in config.trusted_proxy_cidrs
    )
    key = "antibot-nginx.conf"
    assets[key] = (
        assets[key]
        .replace("127.0.0.1:9443", "public-entry:9443")
        .replace("real_ip_recursive off;", "real_ip_recursive off;\n" + trust)
    )
    return assets


def _compose_antibot(config, *, uid, gid):
    origin = urlsplit(config.public_origin)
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
                    bind_mount(
                        root / "antibot-nginx.conf", "/etc/nginx/nginx.conf"
                    ),
                    bind_mount(
                        root / "antibot-errors.conf",
                        "/etc/nginx/antibot-errors.conf",
                    ),
                    bind_mount(
                        root / "antibot-request.js",
                        "/etc/nginx/antibot-request.js",
                    ),
                    bind_mount(root / "abuse.js", "/etc/nginx/abuse.js"),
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
                "network_mode": "service:public-edge",
                "cpus": 0.5,
                "mem_limit": "128m",
                "pids_limit": 32,
                "ulimits": {"core": 0},
                "environment": {
                    "NVIDIA_VISIBLE_DEVICES": "void",
                    "BIND": "127.0.0.1:8923",
                    "TARGET": " ",
                    "PUBLIC_URL": "",
                    "POLICY_FNAME": "/etc/anubis/policy.yaml",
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
                    bind_mount(
                        root / "antibot-policy.yaml",
                        "/etc/anubis/policy.yaml",
                    ),
                    bind_mount(
                        config.antibot_signing_key_file,
                        "/run/secrets/antibot-signing-key",
                    ),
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
        "apisix_overrides": {
            "add_networks": [NETWORK],
            "depends_on": {"public-edge": {"condition": "service_healthy"}},
        },
    }
    result["services"]["public-edge"]["volumes"].extend(
        bind_mount(
            config.native_gateway_tls / name, f"{tls.MOUNT_ROOT}/{name}"
        )
        for name in generation_files("public-edge")
    )
    result["services"]["public-edge"]["volumes"].append(
        bind_mount(config.state_root / modes.STATE_DIRECTORY, modes.MOUNT)
    )
    return result
