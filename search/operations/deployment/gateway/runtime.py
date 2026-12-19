"""Pure routing profile for one gateway attached to an unchanged CPU release.

The host authenticates source/image authority, the rendered and pinned plans,
completed release proof and exact created gateway/network IDs before calling.
It supplies full unfiltered network inspections and holds the operation locks.
This module does no IO, routes nothing and grants no activation or HTTP claim.
Catalog, inference and ranking proofs remain separate, unchanged obligations.
"""

from __future__ import annotations

import re
from pathlib import Path

from search.operations.catalog import client_lease, policy
from search.operations.config import native_gateway_network
from search.operations.deployment import (
    composition,
    process_identity,
    source_bundle,
)
from search.operations.deployment.release import runtime as release_runtime
from search.operations.shared import private_io

ROLE = "web-nginx"
COMMAND = ["-c", "/etc/nginx/routes/active.conf", "-g", "daemon off;"]
RESOURCE_PROFILE = (0.5, 64 * 1024**2, 32)


class GatewayRuntimeError(ValueError):
    """Fixed diagnostics; never raw Docker output or operator material."""


def _require(condition, code):
    if not condition:
        raise GatewayRuntimeError("gateway_runtime_" + code)


def _same(left, right):
    return private_io.canonical(left) == private_io.canonical(right)


def _plan(gateway, release, lease, image_proof):
    if type(gateway) is not dict or set(gateway) != {
        "name",
        "services",
        "networks",
        "x-depositar-plan",
    }:
        raise GatewayRuntimeError("gateway_runtime_plan_invalid")
    services = gateway["services"]
    if (
        gateway["name"] != composition.GATEWAY_PROJECT
        or type(services) is not dict
        or set(services) != {ROLE}
    ):
        raise GatewayRuntimeError("gateway_runtime_plan_invalid")
    _require(
        type(image_proof) is dict
        and set(image_proof) == client_lease.IMAGE_FIELDS
        and type(image_proof["schema_version"]) is int
        and image_proof["schema_version"] == 1
        and image_proof["revision"] == lease["revision"]
        and image_proof["service"] == ROLE
        and type(image_proof["source_sha256"]) is str
        and source_bundle.DIGEST.fullmatch(image_proof["source_sha256"])
        and type(image_proof["image_id"]) is str
        and policy.IMAGE_ID.fullmatch(image_proof["image_id"])
        and type(image_proof["image_environment_sha256"]) is str
        and source_bundle.DIGEST.fullmatch(
            image_proof["image_environment_sha256"]
        ),
        "image_proof_invalid",
    )
    website = release["networks"]["website"]["name"]
    ingress = composition.GATEWAY_INGRESS
    native_public = release["x-depositar-plan"].get("native_public")
    _require(
        _same(
            gateway["networks"],
            composition.gateway_networks(website, native_public),
        ),
        "network_plan_invalid",
    )
    api = release["services"]["conversation-api"]
    uid, gid = (int(value) for value in api["user"].split(":"))
    api_key = next(
        value
        for value in api["volumes"]
        if value["target"] == "/run/secrets/api_key"
    )
    route_root = Path(api_key["source"]).parent.parent / "gateway/routes"
    labels = release_runtime._labels(lease, ROLE, image_proof["source_sha256"])
    expected = {
        **composition._runtime(
            uid, gid, cpus=0.5, memory=64 * 1024**2, pids=32
        ),
        "image": image_proof["image_id"],
        "labels": labels,
        "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
        "command": COMMAND,
        "networks": composition.gateway_attachments(native_public),
        "ports": composition.gateway_ports(),
        "volumes": composition.gateway_mounts(route_root, native_public),
        "healthcheck": composition.gateway_health(),
    }
    _require(_same(services[ROLE], expected), "service_plan_invalid")
    alias = release["name"] + "-web"
    _require(
        _same(
            gateway["x-depositar-plan"],
            composition._plan(
                lease["revision"],
                singleton=True,
                route_publication_required=True,
                immutable_built_images_required=True,
                approved_upstream=alias + ":8000",
                route_text=composition._route_text(
                    alias, native_public=native_public
                ),
            ),
        ),
        "route_plan_invalid",
    )
    return expected, website, ingress


def _validated(shared_clients):
    if shared_clients is None:
        return None
    try:
        proofs = client_lease.validate_clients(shared_clients)
    except client_lease.LeaseError:
        raise GatewayRuntimeError(
            "gateway_runtime_client_lease_invalid"
        ) from None
    return list(zip(shared_clients, proofs))


def _gateway(row, service, image, proof, container_id, *, starting=False):
    if type(row) is not dict:
        raise GatewayRuntimeError("gateway_runtime_container_invalid")
    config, host = row.get("Config"), row.get("HostConfig")
    if (
        type(config) is not dict
        or type(host) is not dict
        or type(row.get("State")) is not dict
        or type(row.get("NetworkSettings")) is not dict
    ):
        raise GatewayRuntimeError("gateway_runtime_container_invalid")
    labels = config.get("Labels")
    _require(
        row.get("Id") == container_id
        and row.get("Name")
        == "/" + composition.GATEWAY_PROJECT + "-web-nginx-1"
        and type(labels) is dict
        and all(
            labels.get(key) == value
            for key, value in {
                **service["labels"],
                "com.docker.compose.project": composition.GATEWAY_PROJECT,
                "com.docker.compose.service": ROLE,
                "com.docker.compose.oneoff": "False",
                "com.docker.compose.container-number": "1",
            }.items()
        ),
        "identity_changed",
    )
    built = image.get("Config") if type(image) is dict else None
    if type(built) is not dict:
        raise GatewayRuntimeError("gateway_runtime_image_identity_changed")
    _require(
        image.get("Id")
        == proof["image_id"]
        == row.get("Image")
        == config.get("Image"),
        "image_identity_changed",
    )
    _require(
        public_contract_supported(service, built), "public_contract_changed"
    )
    _require(
        built.get("Entrypoint") == ["nginx"]
        and built.get("Cmd") == ["-g", "daemon off;"]
        and built.get("User") == "1000:1000"
        and all(
            built.get("Labels", {}).get(key) == value
            for key, value in service["labels"].items()
        ),
        "image_contract_changed",
    )
    _require(
        config.get("Cmd") == COMMAND
        and config.get("Entrypoint") == built.get("Entrypoint")
        and config.get("WorkingDir", "") == built.get("WorkingDir", "")
        and config.get("StopSignal", "") == built.get("StopSignal", ""),
        "command_changed",
    )
    environment = source_bundle.parse_image_environment(built.get("Env"))
    _require(
        client_lease.lease_digest(environment)
        == proof["image_environment_sha256"]
        and source_bundle.parse_image_environment(config.get("Env"))
        == environment | service["environment"],
        "environment_changed",
    )
    release_runtime._running(row, starting=starting)
    release_runtime._runtime_resources(row, service, RESOURCE_PROFILE)
    mounts = row.get("Mounts")
    _require(
        type(mounts) is list
        and all(
            type(mount) is dict
            and (
                mount.get("RW") is True
                if mount.get("Type") == "tmpfs"
                else mount.get("RW") is False
            )
            for mount in mounts
        ),
        "mount_request_changed",
    )
    release_runtime._mounts(row, service)
    _mount_requests(host, service["volumes"])
    _ports(row, service, built)


def _mount_requests(host, volumes):
    _require(
        host.get("Binds") in (None, [])
        and type(host.get("Mounts")) is list
        and len(host["Mounts"]) == len(volumes),
        "mount_request_changed",
    )
    by_target = {mount.get("Target"): mount for mount in host["Mounts"]}
    for volume in volumes:
        _mount_request(by_target.get(volume["target"]), volume)


def _mount_request(mount, volume):
    _require(
        type(mount) is dict
        and set(mount)
        <= {
            "Type",
            "Source",
            "Target",
            "ReadOnly",
            "Consistency",
            "BindOptions",
        }
        and all(
            mount.get(key) == value
            for key, value in {
                "Type": "bind",
                "Source": volume["source"],
                "Target": volume["target"],
            }.items()
        )
        and mount.get("ReadOnly") is True
        and mount.get("Consistency", "") == ""
        and any(
            _same(mount.get("BindOptions", {}), options)
            for options in (
                {},
                {"CreateMountpoint": False},
                {"Propagation": "rprivate"},
                {"CreateMountpoint": False, "Propagation": "rprivate"},
            )
        ),
        "mount_request_changed",
    )


def public_contract_supported(service, built):
    return (
        isinstance(service["networks"], list)
        or built.get("Labels", {}).get(composition.NATIVE_PUBLIC_LABEL)
        == composition.NATIVE_GATEWAY_VERSION
    )


def _ingress_peers(network, gateway_id, native_public):
    peers = network["Containers"]
    if native_public is None:
        return set(peers) == {gateway_id}
    subnet = native_gateway_network(native_public["subnet"])
    spec = composition.gateway_ingress(native_public)["ipam"]["config"][0]
    expected = [
        {
            "Subnet": spec["subnet"],
            "Gateway": spec["gateway"],
            "IPRange": spec["ip_range"],
        }
    ]
    if (
        network.get("IPAM", {}).get("Config") != expected
        or peers.get(gateway_id, {}).get("IPv4Address") != f"{subnet[2]}/29"
    ):
        return False
    others = [peer for cid, peer in peers.items() if cid != gateway_id]
    if not others:
        return True
    from search.operations.deployment.public_entry.profile import PROJECT

    return (
        len(others) == 1
        and others[0].get("Name") == PROJECT + "-public-entry-1"
        and others[0].get("IPv4Address") == f"{subnet[3]}/29"
    )


def _network_policies(gateway, compose):
    native = compose["x-depositar-plan"].get("native_public")
    return {
        spec["name"]: (
            compose["name"]
            if role == "route"
            else composition.GATEWAY_PROJECT,
            "website" if role == "route" else role,
            spec.get("internal", role == "route"),
            spec.get("driver_opts", {}),
            native if role == "ingress" else None,
        )
        for role, spec in gateway["networks"].items()
    }


def _check_network(network, policy, gateway_id, release_ids):
    project, role, internal, options, native = policy
    _require(
        network.get("Driver") == "bridge"
        and network.get("Scope") == "local"
        and network.get("Internal") is internal
        and network.get("Attachable") is False
        and network.get("Ingress") is False
        and network.get("EnableIPv6") is False
        and all(
            network.get("Options", {}).get(k) == v for k, v in options.items()
        )
        and type(network.get("Labels")) is dict
        and network["Labels"].get("com.docker.compose.project") == project
        and network["Labels"].get("com.docker.compose.network") == role
        and type(network.get("Containers")) is dict
        and (
            set(network["Containers"]) == release_ids | {gateway_id}
            if role == "website"
            else _ingress_peers(network, gateway_id, native)
        ),
        "network_peers_changed",
    )


def _ports(row, service, built):
    bindings = {
        f"{port['target']}/tcp": [
            {"HostIp": port["host_ip"], "HostPort": port["published"]}
        ]
        for port in service["ports"]
    }
    _require(
        _same(row["HostConfig"].get("PortBindings"), bindings),
        "port_binding_changed",
    )
    exposed = built.get("ExposedPorts", {})
    _require(
        type(exposed) is dict
        and all(
            re.fullmatch(r"[1-9][0-9]{0,4}/tcp", key) and value == {}
            for key, value in exposed.items()
        ),
        "image_ports_invalid",
    )
    ports = dict.fromkeys(exposed) | bindings
    _require(
        _same(row["NetworkSettings"].get("Ports"), ports),
        "port_binding_changed",
    )


def _network_ids(policies, expected_ids, client_ids, private_id):
    for name, (_, role, _, _, _) in policies.items():
        if role == "private":
            _require(
                type(private_id) is str
                and policy.CONTAINER_ID.fullmatch(private_id)
                and private_id
                not in set(expected_ids.values()) | set(client_ids),
                "network_identity_changed",
            )
            expected_ids[name] = private_id
    return expected_ids


def _network_inventory(networks, expected_ids):
    by_network = {}
    for network in networks:
        _require(
            type(network) is dict
            and network.get("Name") in expected_ids
            and network["Name"] not in by_network
            and network.get("Id") == expected_ids[network["Name"]],
            "network_identity_changed",
        )
        by_network[network["Name"]] = network
    _require(set(by_network) == set(expected_ids), "network_identity_changed")
    return by_network


def _verify_attachments(
    gateway, by_network, expected_ids, gateway_container_id
):
    attachments = gateway["NetworkSettings"].get("Networks")
    if (
        gateway["HostConfig"].get("NetworkMode") not in expected_ids
        or type(attachments) is not dict
        or set(attachments) != set(expected_ids)
    ):
        raise GatewayRuntimeError("gateway_runtime_network_attachment_changed")
    for name, attachment in attachments.items():
        if type(attachment) is not dict:
            raise GatewayRuntimeError(
                "gateway_runtime_network_attachment_changed"
            )
        endpoint = attachment.get("EndpointID")
        _require(
            attachment.get("NetworkID") == expected_ids[name]
            and type(endpoint) is str
            and policy.CONTAINER_ID.fullmatch(endpoint)
            and by_network[name]["Containers"][gateway_container_id].get(
                "EndpointID"
            )
            == endpoint,
            "network_attachment_changed",
        )


def validate_runtime(
    compose,
    images,
    containers,
    networks,
    lease,
    *,
    gateway_compose,
    gateway_image,
    gateway_image_proof,
    gateway_container_id,
    ingress_network_id,
    release_proof,
    catalog_identity,
    image_proof,
    image_environment,
    catalog_network,
    shared_clients=None,
    gateway_starting=False,
    private_network_id=None,
):
    """Verify the four website peers and the permitted ingress peers.

    ``release_proof`` is the previously authenticated pre-routing release
    proof. Gateway/container/network IDs must come from the host's sealed
    creation evidence. CPU capabilities are checked again against their
    existing lease; the entire website and ingress peer sets are then checked
    without filtering. The caller separately proves unfiltered catalog/GPU
    networks and route bytes.

    ``shared_clients`` has the release check's meaning: while a second
    release starts beside this routed one, both registered API clients are
    validated together and this release must match one of them exactly.

    ``gateway_starting`` also accepts a gateway on which Docker has run no
    health check yet. Only a switch passes it, after running that check's
    command in the gateway itself and before routing it; every later
    snapshot requires Docker's own healthy state.
    """
    try:
        _require(
            type(containers) is list
            and len(containers) == 4
            and type(networks) is list
            and type(gateway_container_id) is str
            and policy.CONTAINER_ID.fullmatch(gateway_container_id)
            and type(ingress_network_id) is str
            and policy.CONTAINER_ID.fullmatch(ingress_network_id),
            "inventory_invalid",
        )
        gateways = [
            row
            for row in containers
            if type(row) is dict and row.get("Id") == gateway_container_id
        ]
        _require(len(gateways) == 1, "identity_changed")
        cpu = [row for row in containers if row is not gateways[0]]
        by_role, client = release_runtime._validate_containers(
            compose,
            images,
            cpu,
            lease,
            catalog_identity=catalog_identity,
            image_proof=image_proof,
            image_environment=image_environment,
            catalog_network=catalog_network,
            validated_clients=_validated(shared_clients),
        )
        current_release = release_runtime._proof(by_role, client)
        _require(
            _same(current_release, release_proof), "release_identity_changed"
        )
        _require(
            gateway_container_id
            not in set(current_release["container_ids"].values())
            | set(client["core_container_ids"].values())
            and ingress_network_id not in set(client["network_ids"].values()),
            "identity_collision",
        )
        service, website, ingress = _plan(
            gateway_compose, compose, lease, gateway_image_proof
        )
        gateway = gateways[0]
        _gateway(
            gateway,
            service,
            gateway_image,
            gateway_image_proof,
            gateway_container_id,
            starting=gateway_starting,
        )
        policies = _network_policies(gateway_compose, compose)
        expected_ids = _network_ids(
            policies,
            {
                website: client["network_ids"][website],
                ingress: ingress_network_id,
            },
            client["network_ids"].values(),
            private_network_id,
        )
        by_network = _network_inventory(networks, expected_ids)
        release_ids = {row["Id"] for row in by_role.values()}
        for name, network in by_network.items():
            _check_network(
                network, policies[name], gateway_container_id, release_ids
            )
        _verify_attachments(
            gateway, by_network, expected_ids, gateway_container_id
        )
        all_roles = by_role | {ROLE: gateway}
        return {
            "container_ids": {
                role: row["Id"] for role, row in sorted(all_roles.items())
            },
            "network_ids": dict(client["network_ids"]) | expected_ids,
            "start_identity_sha256": process_identity.start_identity_sha256(
                all_roles
            ),
            "release_proof_sha256": client_lease.lease_digest(release_proof),
            "gateway_compose_sha256": client_lease.lease_digest(
                gateway_compose
            ),
            "gateway_image_proof_sha256": client_lease.lease_digest(
                gateway_image_proof
            ),
        }
    except GatewayRuntimeError:
        raise
    except (
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        raise GatewayRuntimeError("gateway_runtime_snapshot_invalid") from None
