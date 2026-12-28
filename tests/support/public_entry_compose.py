"""Render the disposable public-entry Compose fixture used in tests."""

import json
import os
from dataclasses import dataclass
from ipaddress import IPv4Network
from itertools import chain
from pathlib import Path
from urllib.parse import urlsplit

from depositarai.operations.deployment import gateway_config, tls
from depositarai.operations.deployment.public_entry.policy import EntryQuotas
from depositarai.operations.image_recipes import APISIX_IMAGE, REDIS_BASE
from depositarai.operations.shared import redis_retention
from depositarai.operations.shared.container_logging import logging_config
from scripts.ci.web.web_sessions import bind_mount
from tests.support import public_entry_modes as modes
from tests.support.public_entry_antibot import (
    INGRESS,
    NETWORK,
    generation_files,
    pinned_edge,
    render_antibot,
)

GATEWAY_INGRESS = "depositar-ai-gateway_ingress"
PROJECT = "depositar-ai-public-entry"
EDGE_LINK = "depositar-edge-tls-link"
PRIVATE_RANGES = tuple(
    map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
)


@dataclass(frozen=True, kw_only=True)
class PublicEntryConfig(EntryQuotas):
    """The settings of one disposable entry, with its quotas."""

    state_root: Path
    public_origin: str
    trusted_proxy_cidrs: tuple[str, ...]
    network_subnets: dict[str, str]
    edge_secret_file: Path
    redis_password_file: Path
    guest_session_secret_file: Path
    antibot_signing_key_file: Path
    loopback_port: int = 18084
    native_gateway_subnet: str | None = None
    native_gateway_tls: Path | None = None
    edge_tls_subnet: str | None = None
    abuse_allowlist: tuple[str, ...] = ()
    observability_access: bool = False


def example_config(**settings):
    """Return settings for a test that starts no container."""
    root = Path("/fixture")
    private = IPv4Network("10.0.0.0/26")
    names = ("website", "quota", "outbound", NETWORK)
    return PublicEntryConfig(
        **{
            "state_root": root,
            "public_origin": "https://search.example.org",
            "trusted_proxy_cidrs": ("127.0.0.2/32",),
            "network_subnets": {
                name: str(subnet)
                for name, subnet in zip(names, private.subnets(new_prefix=28))
            },
            "edge_secret_file": root / "edge",
            "redis_password_file": root / "redis",
            "guest_session_secret_file": root / "guest",
            "antibot_signing_key_file": root / "antibot",
            **settings,
        }
    )


def publishing_subnet(config):
    """Select the first free /28 after the edge within its private range."""
    peers = [
        IPv4Network(subnet)
        for subnet in (
            *config.network_subnets.values(),
            config.native_gateway_subnet,
            config.edge_tls_subnet,
        )
        if subnet is not None
    ]
    edge = IPv4Network(config.network_subnets[NETWORK])
    private = next(pool for pool in PRIVATE_RANGES if edge.subnet_of(pool))
    start, step = int(edge.broadcast_address) + 1, 16
    addresses = chain(
        range(start, int(private.broadcast_address) + 1, step),
        range(int(private.network_address), start, step),
    )
    blocks = (IPv4Network((address, 28)) for address in addresses)
    return next(
        block
        for block in blocks
        if not any(block.overlaps(peer) for peer in peers)
    )


def _website_upstream(config):
    host, port = "public-frontend", 8080
    if config.native_gateway_subnet is not None:
        host = IPv4Network(config.native_gateway_subnet)[2]
        port = gateway_config.PUBLIC_GATEWAY_PORT
    return f"{host}:{port}"


def _attach_native_gateway(config, compose):
    if config.native_gateway_subnet is None:
        return
    network = IPv4Network(config.native_gateway_subnet)
    compose["networks"]["native-gateway"] = {
        "external": True,
        "name": GATEWAY_INGRESS,
    }
    entry = compose["services"]["public-entry"]
    entry["networks"] = {
        **{name: {} for name in entry["networks"]},
        "native-gateway": {"ipv4_address": str(network[3])},
    }
    entry["volumes"].extend(
        bind_mount(
            config.native_gateway_tls / name, f"{tls.MOUNT_ROOT}/{name}"
        )
        for name in generation_files("public-entry")
    )


def _apisix_healthcheck(config):
    # The edge's own readiness is local. Once APISIX starts, this probe
    # follows both authenticated hops and waits for the routed website server.
    address = (
        "public-edge/8080"
        if config.native_gateway_subnet
        else "127.0.0.1/9080"
    )
    authority = urlsplit(config.public_origin).netloc
    return {
        "test": [
            "CMD",
            "/bin/bash",
            "-c",
            f"exec 3<>/dev/tcp/{address}; printf "
            f"'GET /healthz HTTP/1.1\\r\\nHost: {authority}"
            "\\r\\nConnection: close\\r\\n\\r\\n' >&3;"
            " IFS=' ' read -r protocol status message "
            '<&3; test "$$status" = 200',
        ],
        "interval": "5s",
        "timeout": "3s",
        "retries": 12,
    }


def _apisix_assets(config):
    routes = gateway_config.render_policy_routes(
        config,
        public_origin=config.public_origin,
        trusted_networks=(
            *config.trusted_proxy_cidrs,
            *config.network_subnets.values(),
        ),
        website=_website_upstream(config),
        gateway_tls=bool(config.native_gateway_subnet),
    )
    _, edge_peer = pinned_edge(config.network_subnets[NETWORK])
    serial = None
    if config.native_gateway_subnet is not None:
        serial = tls.certificate_serial(
            config.native_gateway_tls / "public-edge.pem"
        )
    return gateway_config.render_apisix_config(
        routes, edge_peer=edge_peer, tls_client_serial=serial
    )


def _attach_origin_link(config, compose):
    if config.edge_tls_subnet is None:
        return
    name = "edge-tls"
    network = IPv4Network(config.edge_tls_subnet)
    compose["networks"][name] = {
        "external": True,
        "name": EDGE_LINK,
    }
    entry = compose["services"]["public-edge"]
    if isinstance(entry["networks"], list):
        entry["networks"] = {peer: {} for peer in entry["networks"]}
    entry["networks"][name] = {"ipv4_address": str(network[3])}


def render_public_entry(config):
    """Return the Compose project and the files of a disposable entry."""
    uid, gid = os.geteuid(), os.getegid()
    root = config.state_root / "public-entry"
    startup = (
        "/etc/depositar" if config.native_gateway_subnet else "/run/entry"
    )
    assets = _apisix_assets(config)
    runtime = {
        "user": f"{uid}:{gid}",
        "runtime": "runc",
        "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "restart": "unless-stopped",
        "logging": logging_config(),
    }
    compose = {
        "name": PROJECT,
        "services": {
            "public-entry": {
                **runtime,
                "image": APISIX_IMAGE,
                "entrypoint": ["/bin/sh", startup + "/apisix-start.sh"],
                "cpus": 1,
                "mem_limit": "512m",
                "pids_limit": 64,
                "ports": [
                    {
                        "target": 9080,
                        "published": str(config.loopback_port),
                        "host_ip": "127.0.0.1",
                        "protocol": "tcp",
                    }
                ],
                "networks": ["website", "quota", "outbound"],
                "depends_on": {
                    "quota-redis": {"condition": "service_healthy"}
                },
                "healthcheck": _apisix_healthcheck(config),
                "tmpfs": [
                    f"/tmp:rw,noexec,nosuid,size=16m,uid={uid},gid={gid}",
                    f"/usr/local/apisix/conf:rw,noexec,nosuid,size=16m,uid={uid},gid={gid}",
                    f"/usr/local/apisix/logs:rw,noexec,nosuid,size=16m,uid={uid},gid={gid}",
                ],
                "volumes": [
                    bind_mount(
                        root / "config.yaml",
                        "/usr/local/apisix/conf/config.yaml",
                    ),
                    bind_mount(
                        root / "apisix.yaml",
                        "/usr/local/apisix/conf/apisix.yaml",
                    ),
                    bind_mount(
                        root / "apisix-start.sh",
                        startup + "/apisix-start.sh",
                    ),
                    bind_mount(
                        root / "depositar_identity.lua",
                        (
                            "/usr/local/apisix/deps/share/lua/5.1/"
                            "depositar_identity.lua"
                        ),
                    ),
                    bind_mount(
                        root / "depositar-quota-response.lua",
                        (
                            "/usr/local/apisix/apisix/plugins/"
                            "depositar-quota-response.lua"
                        ),
                    ),
                    bind_mount(
                        root / "depositar-quota-refund.lua",
                        (
                            "/usr/local/apisix/apisix/plugins/"
                            "depositar-quota-refund.lua"
                        ),
                    ),
                    bind_mount(
                        root / "depositar-abuse.lua",
                        "/usr/local/apisix/apisix/plugins/depositar-abuse.lua",
                    ),
                    bind_mount(
                        config.edge_secret_file, "/run/secrets/edge-key"
                    ),
                    bind_mount(
                        config.redis_password_file,
                        "/run/secrets/redis-password",
                    ),
                ],
            },
            "quota-redis": {
                **runtime,
                "image": REDIS_BASE,
                "entrypoint": ["/bin/sh", startup + "/redis-start.sh"],
                "cpus": 0.5,
                "mem_limit": "128m",
                "pids_limit": 32,
                "networks": ["quota"],
                "tmpfs": [
                    f"/tmp:rw,noexec,nosuid,size=4m,uid={uid},gid={gid}"
                ],
                "volumes": [
                    bind_mount(
                        root / "redis-start.sh",
                        startup + "/redis-start.sh",
                    ),
                    bind_mount(root / "redis.conf", "/etc/redis/redis.conf"),
                    bind_mount(
                        config.redis_password_file,
                        "/run/secrets/redis-password",
                    ),
                    bind_mount(root / "redis-data", "/data", read_only=False),
                ],
                "healthcheck": {
                    "test": redis_retention.healthcheck(
                        "gateway", "/run/secrets/redis-password"
                    ),
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 6,
                },
            },
        },
        "networks": {
            "website": {"internal": True},
            "quota": {"internal": True},
            "outbound": {"internal": False},
        },
    }
    entry = compose["services"]["public-entry"]
    entry["volumes"].append(
        bind_mount(
            config.guest_session_secret_file,
            "/run/secrets/guest-session-secret",
        )
    )
    protection = render_antibot(config, uid=uid, gid=gid)
    if config.tightened_quotas:
        entry["volumes"].append(
            bind_mount(config.state_root / modes.STATE_DIRECTORY, modes.MOUNT)
        )
    assets.update(protection["assets"])
    compose["services"].update(protection["services"])
    compose["networks"].update(protection["networks"])
    state_directories = ["redis-data", *protection["state_directories"]]
    overrides = protection["apisix_overrides"]
    entry["ports"] = overrides["ports"]
    entry["networks"] += overrides["add_networks"]
    entry["depends_on"].update(overrides["depends_on"])
    for name, subnet in config.network_subnets.items():
        compose["networks"][name]["ipam"] = {"config": [{"subnet": subnet}]}
    compose["networks"][INGRESS]["ipam"] = {
        "config": [{"subnet": str(publishing_subnet(config))}]
    }
    dynamic, _ = pinned_edge(config.network_subnets["antibot-gateway"])
    # Other containers draw from the lower half; the edge keeps its fixed
    # address in the upper half.
    compose["networks"]["antibot-gateway"]["ipam"]["config"][0]["ip_range"] = (
        dynamic
    )
    _attach_native_gateway(config, compose)
    _attach_origin_link(config, compose)
    return {
        "state_directories": state_directories,
        "compose": compose,
        "assets": assets,
        "apisix_routes": json.loads(
            assets["apisix.yaml"].removesuffix("#END\n")
        ),
    }
