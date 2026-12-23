"""Render the disposable public-entry Compose fixture used in tests."""

import os
from ipaddress import IPv4Network
from itertools import chain
from urllib.parse import urlsplit

from depositarai.operations.config import (
    _BRIDGE_RANGES,
    native_gateway_network,
)
from depositarai.operations.deployment import edge_assets, tls
from depositarai.operations.deployment.public_entry import redis_disk
from depositarai.operations.deployment.public_entry.profile import (
    PublicEntryConfig,
    _require,
    validate_public_entry_config,
)
from depositarai.operations.deployment.public_entry.quota import CEILINGS
from depositarai.operations.image_recipes import APISIX_IMAGE, REDIS_BASE
from depositarai.operations.shared import redis_retention
from depositarai.operations.shared.container_logging import logging_config
from depositarai.website_backend.origin import NATIVE_PUBLIC_VERSION
from tests.support import public_entry_modes as modes
from tests.support.public_entry_antibot import (
    INGRESS,
    NETWORK,
    pinned_edge,
    render_antibot,
)

GATEWAY_INGRESS = "depositar-ai-gateway_ingress"
PROJECT = "depositar-ai-public-entry"
EDGE_LINK = "depositar-edge-tls-link"


def _mount(source, target, *, read_only=True):
    return {
        "type": "bind",
        "source": str(source),
        "target": target,
        "read_only": read_only,
        "bind": {"create_host_path": False},
    }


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
    private = next(pool for pool in _BRIDGE_RANGES if edge.subnet_of(pool))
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
        host = native_gateway_network(config.native_gateway_subnet)[2]
        port = edge_assets.PUBLIC_GATEWAY_PORT
    return f"{host}:{port}"


def _entry_plan(config):
    plan = {
        "schema_version": 1,
        "status": "public_entry_prepared_requires_web_binding",
        "public_origin": config.public_origin,
        "runtime_verified": False,
        "upstream": _website_upstream(config),
        "external_https_proxy_required": True,
        "quota_counts": "admitted_requests_except_proven_busy",
        "anonymous_ai": True,
        "access_mode": config.access_mode,
        "antibot_enabled": config.antibot_enabled,
    }
    if config.native_gateway_subnet is not None:
        plan.update(
            status="public_entry_prepared",
            native_gateway={
                "version": NATIVE_PUBLIC_VERSION,
                "subnet": config.native_gateway_subnet,
            },
        )
    if config.tightened_quotas:
        plan["quota_modes"] = {
            "normal": {name: getattr(config, name) for name in CEILINGS},
            "tightened": config.tightened_quotas,
        }
    return plan


def _attach_native_gateway(config, compose):
    if config.native_gateway_subnet is None:
        return
    network = native_gateway_network(config.native_gateway_subnet)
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
        _mount(config.native_gateway_tls / name, f"{tls.MOUNT_ROOT}/{name}")
        for name in tls.generation_files("public-entry")
    )


def _apisix_healthcheck(config):
    # The edge's own readiness is local. Once APISIX starts, this probe
    # follows both authenticated hops and waits for the routed BFF.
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
    routes = edge_assets.render_policy_routes(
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
    return edge_assets.render_apisix_config(
        routes, edge_peer=edge_peer, tls_client_serial=serial
    )


def _attach_origin_link(config, compose):
    if config.edge_tls_subnet is None:
        return
    name = "edge-tls"
    network = native_gateway_network(config.edge_tls_subnet)
    compose["networks"][name] = {
        "external": True,
        "name": EDGE_LINK,
    }
    entry = compose["services"]["public-edge"]
    if isinstance(entry["networks"], list):
        entry["networks"] = {peer: {} for peer in entry["networks"]}
    entry["networks"][name] = {"ipv4_address": str(network[3])}


def render_public_entry(config, *, uid=None, gid=None):
    """Return deployment assets without creating files or touching Docker.

    A standalone entry still needs its authenticated website image pair.
    """
    uid = os.geteuid() if uid is None else uid
    gid = os.getegid() if gid is None else gid
    _require(isinstance(config, PublicEntryConfig), "config_invalid")
    _require(
        all(type(v) is int and 1 <= v <= 2**31 - 1 for v in (uid, gid)),
        "operator_invalid",
    )
    # The private inputs must belong to the user that will read them.
    _require(uid == os.geteuid(), "state_root_unsafe")
    config = validate_public_entry_config(config.to_dict())
    root = config.state_root / "public-entry"
    startup = (
        "/etc/depositar" if config.native_gateway_subnet else "/run/entry"
    )
    assets, apisix_config, routes_config = _apisix_assets(config)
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
                    _mount(
                        root / "config.yaml",
                        "/usr/local/apisix/conf/config.yaml",
                    ),
                    _mount(
                        root / "apisix.yaml",
                        "/usr/local/apisix/conf/apisix.yaml",
                    ),
                    _mount(
                        root / "apisix-start.sh",
                        startup + "/apisix-start.sh",
                    ),
                    _mount(
                        root / "depositar_identity.lua",
                        (
                            "/usr/local/apisix/deps/share/lua/5.1/"
                            "depositar_identity.lua"
                        ),
                    ),
                    _mount(
                        root / "depositar-quota-response.lua",
                        (
                            "/usr/local/apisix/apisix/plugins/"
                            "depositar-quota-response.lua"
                        ),
                    ),
                    _mount(
                        root / "depositar-quota-refund.lua",
                        (
                            "/usr/local/apisix/apisix/plugins/"
                            "depositar-quota-refund.lua"
                        ),
                    ),
                    _mount(
                        root / "depositar-abuse.lua",
                        "/usr/local/apisix/apisix/plugins/depositar-abuse.lua",
                    ),
                    _mount(config.edge_secret_file, "/run/secrets/edge-key"),
                    _mount(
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
                    _mount(
                        root / "redis-start.sh",
                        startup + "/redis-start.sh",
                    ),
                    _mount(root / "redis.conf", "/etc/redis/redis.conf"),
                    _mount(
                        config.redis_password_file,
                        "/run/secrets/redis-password",
                    ),
                    _mount(root / "redis-data", "/data", read_only=False),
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
        "x-depositar-plan": _entry_plan(config),
    }
    entry = compose["services"]["public-entry"]
    entry["volumes"].append(
        _mount(
            config.guest_session_secret_file,
            "/run/secrets/guest-session-secret",
        )
    )
    protection = render_antibot(config, uid=uid, gid=gid)
    if config.tightened_quotas:
        entry["volumes"].append(
            _mount(config.state_root / modes.STATE_DIRECTORY, modes.MOUNT)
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
        "apisix_config": apisix_config,
        "apisix_routes": routes_config,
        "redis_config": redis_disk.CONFIG,
        "assets": assets,
        "status": compose["x-depositar-plan"]["status"],
    }
