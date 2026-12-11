"""Pure actual Docker resource and identity proofs; no runtime mutations."""

from __future__ import annotations

from pathlib import Path
import re

from search.operations import model_mount


IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")
SERVICES = frozenset({"opensearch-search", "ollama-embedding"})
LEGACY_SERVICES = SERVICES | {"fess-search"}
SERVICE_SETS = (SERVICES, LEGACY_SERVICES)


def bridge_roles(roles):
    roles = frozenset(roles)
    if roles not in SERVICE_SETS:
        raise RuntimeError("catalog_runtime_service_inventory_changed")
    return roles - {"ollama-embedding"}


LABEL_PREFIX = "io.depositar.ai.catalog."


class RuntimeError(ValueError):
    """An isolated catalog invariant failed."""


DIRECT_WRITE_CODES = frozenset(
    {
        "catalog_direct_index_create_ack_invalid",
        "catalog_direct_index_response_invalid",
        "catalog_direct_index_schema_mismatch",
        "catalog_direct_intent_record_invalid",
        "catalog_direct_intent_digest_mismatch",
        "catalog_direct_readback_intent_mismatch",
        "catalog_direct_document_mismatch",
        "catalog_direct_mget_request_failed",
        "catalog_direct_mget_count_mismatch",
        "catalog_direct_mget_item_invalid",
        "catalog_direct_mget_source_invalid",
        "catalog_direct_bulk_request_failed",
        "catalog_direct_bulk_response_invalid",
        "catalog_direct_bulk_item_invalid",
        "catalog_direct_bulk_shards_invalid",
        "catalog_direct_bulk_entry_too_large",
        "catalog_direct_embedding_request_invalid",
        "catalog_direct_embedding_count_mismatch",
        "catalog_direct_retry_payload_missing",
        "catalog_direct_refresh_request_failed",
        "catalog_direct_refresh_shards_invalid",
    }
)


def catalog_bundle_target(bundle_id):
    """Preserve the verified content-addressed basename inside a helper."""
    if (
        type(bundle_id) is not str
        or re.fullmatch(r"[0-9a-f]{64}", bundle_id) is None
    ):
        raise RuntimeError("catalog_admin_bundle_id_invalid")
    return "/catalog/sha256-" + bundle_id


def _tmpfs(value):
    result = {}
    if type(value) is list:
        for entry in value:
            target, options = entry.split(":", 1)
            if target in result:
                raise RuntimeError("catalog_tmpfs_duplicate")
            result[target] = frozenset(options.split(","))
    elif type(value) is dict:
        result = {
            name: frozenset(options.split(","))
            for name, options in value.items()
        }
    else:
        raise RuntimeError("catalog_tmpfs_invalid")
    return result


def _private_namespaces(host):
    return all(
        host.get(name, "") in allowed
        for name, allowed in {
            "Runtime": {"runc"},
            "PidMode": {"", "default"},
            "IpcMode": {"", "private"},
            "UTSMode": {"", "default"},
            "UsernsMode": {"", "default"},
        }.items()
    )


def _memory_bytes(value):
    """Normalize canonical byte counts; reject units and permissive input."""
    if (
        type(value) is str
        and re.fullmatch(r"[1-9][0-9]{0,18}", value) is not None
    ):
        value = int(value)
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise RuntimeError("catalog_runtime_memory_bytes_invalid")
    return value


def _volume_name(compose, mount):
    definition = compose.get("volumes", {}).get(mount.get("source"), {})
    name = definition.get("name")
    if model_mount.is_model_mount(mount, "embedding", "/models"):
        if definition != {"name": mount["source"], "external": True}:
            raise RuntimeError("catalog_runtime_volume_profile_changed")
        return mount["source"]
    if (
        mount.get("source") != "catalog-index"
        or mount.get("target") != "/usr/share/opensearch/data"
        or definition
        != {"name": compose.get("name", "") + "-index", "external": True}
        or definition.get("external") is not True
        or type(name) is not str
    ):
        raise RuntimeError("catalog_runtime_volume_profile_changed")
    return name


def require_healthy(state):
    """Require a running, healthy service from Docker's inspected state."""
    if (
        state.get("Running") is not True
        or state.get("Paused")
        or state.get("OOMKilled")
        or state.get("Health", {}).get("Status") != "healthy"
    ):
        raise RuntimeError("catalog_runtime_not_healthy")


def _validate_execution_profile(row, config, host, state, expected):
    """Prove one core service's resources, health, ports and environment."""
    if (
        config.get("User") != expected["user"]
        or host.get("ReadonlyRootfs") is not True
        or host.get("Privileged")
        or host.get("DeviceRequests")
        or host.get("Devices")
        or host.get("CapDrop") != ["ALL"]
        or host.get("CapAdd")
        or host.get("SecurityOpt") != ["no-new-privileges:true"]
        or host.get("AutoRemove")
        or host.get("VolumesFrom")
        or host.get("Init") is not True
        or not _private_namespaces(host)
        or host.get("NanoCpus") != int(float(expected["cpus"]) * 10**9)
        or _memory_bytes(host.get("Memory"))
        != _memory_bytes(expected["mem_limit"])
        or _memory_bytes(host.get("MemorySwap"))
        != _memory_bytes(expected["memswap_limit"])
        or host.get("PidsLimit") != expected["pids_limit"]
        or host.get("RestartPolicy", {}).get("Name") != expected["restart"]
        or host.get("LogConfig", {}).get("Type")
        != expected["logging"]["driver"]
        or host.get("LogConfig", {}).get("Config")
        != expected["logging"]["options"]
        or _tmpfs(host.get("Tmpfs") or {}) != _tmpfs(expected["tmpfs"])
        or _ulimits(host.get("Ulimits") or [])
        != _ulimits(expected.get("ulimits", {}))
    ):
        raise RuntimeError("catalog_runtime_resource_policy_changed")
    require_healthy(state)
    health = config.get("Healthcheck") or {}
    approved = expected["healthcheck"]
    if (
        health.get("Test") != approved["test"]
        or health.get("Retries") != approved["retries"]
        or any(
            health.get(actual, 0) != _duration(approved.get(setting, "0s"))
            for actual, setting in (
                ("Interval", "interval"),
                ("Timeout", "timeout"),
                ("StartPeriod", "start_period"),
                ("StartInterval", "start_interval"),
            )
        )
    ):
        raise RuntimeError("catalog_runtime_healthcheck_changed")
    if any(host.get("PortBindings", {}).values()) or any(
        row.get("NetworkSettings", {}).get("Ports", {}).values()
    ):
        raise RuntimeError("catalog_runtime_publishes_a_port")
    environment = {}
    for entry in config.get("Env") or []:
        key, value = entry.split("=", 1)
        if key in environment:
            raise RuntimeError("catalog_runtime_duplicate_environment")
        environment[key] = value
    if any(
        environment.get(key) != str(value)
        for key, value in expected["environment"].items()
    ):
        raise RuntimeError("catalog_runtime_environment_changed")


def _validate_mount_profile(compose, name, row, host, expected):
    """Prove the exact mounts and named index volume options."""
    mounts = [
        (
            mount.get("Type"),
            mount.get("Name")
            if mount.get("Type") == "volume"
            else mount.get("Source"),
            mount.get("Destination"),
            mount.get("RW"),
        )
        for mount in row.get("Mounts") or []
        if mount.get("Type") != "tmpfs"
    ]
    expected_mounts = [
        (
            mount["type"],
            _volume_name(compose, mount)
            if mount["type"] == "volume"
            else mount["source"],
            mount["target"],
            not mount.get("read_only", False),
        )
        for mount in expected["volumes"]
    ]
    expected_mounts.extend(
        (
            "bind",
            compose["secrets"][secret["source"]]["file"],
            "/run/secrets/" + secret["target"],
            False,
        )
        for secret in expected.get("secrets", [])
    )
    if len(mounts) != len(set(mounts)) or set(mounts) != set(expected_mounts):
        raise RuntimeError("catalog_runtime_mounts_changed")
    named_mounts = [
        mount
        for mount in row.get("Mounts") or []
        if mount.get("Type") == "volume"
    ]
    _validate_named_mounts(name, named_mounts, host, expected)


def _validate_named_mounts(name, named_mounts, host, expected):
    if name == "ollama-embedding" and named_mounts:
        (approved,) = expected["volumes"]
        if (
            len(named_mounts) != 1
            or not model_mount.is_model_mount(approved, "embedding", "/models")
            or not model_mount.matches_mount(named_mounts[0], host, approved)
        ):
            raise RuntimeError("catalog_runtime_volume_options_changed")
        return
    if named_mounts:
        if (
            name != "opensearch-search"
            or len(named_mounts) != 1
            or named_mounts[0].get("Driver") != "local"
            or named_mounts[0].get("RW") is not True
            or type(named_mounts[0].get("Source")) is not str
            or not Path(named_mounts[0]["Source"]).is_absolute()
        ):
            raise RuntimeError("catalog_runtime_volume_driver_changed")
        host_volumes = [
            mount
            for mount in host.get("Mounts") or []
            if mount.get("Type") == "volume"
        ]
        if (
            len(host_volumes) != 1
            or host_volumes[0].get("Source") != named_mounts[0]["Name"]
            or host_volumes[0].get("Target") != "/usr/share/opensearch/data"
            or host_volumes[0].get("ReadOnly", False) is not False
            or host_volumes[0].get("VolumeOptions") != {"NoCopy": True}
            or host_volumes[0].get("VolumeOptions", {}).get("NoCopy")
            is not True
            or not set(host_volumes[0])
            <= {
                "Type",
                "Source",
                "Target",
                "ReadOnly",
                "VolumeOptions",
                "Consistency",
            }
            or host_volumes[0].get("Consistency", "") not in {"", "default"}
        ):
            raise RuntimeError("catalog_runtime_volume_options_changed")


def validate_core_containers(plan, compose, images, containers):
    """Validate recorded catalog services without making a peer claim.

    This is only a pure container-profile proof. Its caller independently
    authenticates the prepared Compose/image receipts and actual image startup
    commands. The baseline runtime and separately sealed client-lease runtime
    each validate their own unfiltered actual network after this shared check.
    """
    services = set(compose["services"])
    bridge = bridge_roles(services)
    if type(containers) is not list or len(containers) != len(services):
        raise RuntimeError("catalog_runtime_service_inventory_changed")
    by_service = {}
    expected_network = plan["project"] + "_search_backend"
    for row in containers:
        if type(row) is not dict:
            raise RuntimeError("catalog_runtime_identity_changed")
        config, host, state = (
            row.get("Config", {}),
            row.get("HostConfig", {}),
            row.get("State", {}),
        )
        labels = config.get("Labels") or {}
        name = labels.get("com.docker.compose.service")
        if (
            name not in services
            or name in by_service
            or labels.get("com.docker.compose.project") != plan["project"]
            or labels.get("com.docker.compose.oneoff") != "False"
            or CONTAINER_ID.fullmatch(row.get("Id", "")) is None
            or row.get("Image") != images[name]["image_id"]
        ):
            raise RuntimeError("catalog_runtime_identity_changed")
        by_service[name] = row
        expected = compose["services"][name]
        _validate_execution_profile(row, config, host, state, expected)
        _validate_mount_profile(compose, name, row, host, expected)
    if set(by_service) != services:
        raise RuntimeError("catalog_runtime_service_inventory_changed")
    for name, row in by_service.items():
        namespace = (
            "fess-search"
            if services == LEGACY_SERVICES
            else ("opensearch-search")
        )
        mode = (
            "container:" + by_service[namespace]["Id"]
            if name not in bridge
            else expected_network
        )
        if row["HostConfig"].get("NetworkMode") != mode:
            raise RuntimeError("catalog_runtime_network_namespace_changed")
        attachments = set(row.get("NetworkSettings", {}).get("Networks") or {})
        if attachments != ({expected_network} if name in bridge else set()):
            raise RuntimeError("catalog_runtime_network_attachments_changed")
    return {name: row["Id"] for name, row in by_service.items()}


def validate_runtime(plan, compose, images, containers, network):
    """Validate the baseline runtime with exactly its own bridge peers.

    This contract deliberately does not accept client leases or a network from
    which peers have been filtered. The separately named leased-runtime proof
    validates the extended profile without weakening this baseline.
    """
    container_ids = validate_core_containers(plan, compose, images, containers)
    expected_network = plan["project"] + "_search_backend"
    peers = {container_ids[name] for name in bridge_roles(container_ids)}
    if (
        network.get("Name") != expected_network
        or network.get("Internal") is not True
        or network.get("Attachable") is not False
        or set(network.get("Containers") or {}) != peers
        or network.get("Labels", {}).get("com.docker.compose.project")
        != plan["project"]
        or CONTAINER_ID.fullmatch(network.get("Id", "")) is None
    ):
        raise RuntimeError("catalog_runtime_network_peers_changed")
    return {
        "container_ids": container_ids,
        "network_id": network["Id"],
    }


def _ulimits(value):
    if type(value) is dict:
        return {
            name: (entry["soft"], entry["hard"])
            for name, entry in value.items()
        }
    if type(value) is list:
        result = {}
        for entry in value:
            name = entry["Name"]
            if name in result:
                raise RuntimeError("catalog_runtime_duplicate_ulimit")
            result[name] = (entry["Soft"], entry["Hard"])
        return result
    raise RuntimeError("catalog_runtime_ulimits_invalid")


def _duration(value):
    if (
        type(value) is not str
        or len(value) > 126
        or re.fullmatch(
            r"(?:(?:0|[1-9][0-9]{0,18})(?:ns|us|ms|s|m|h)){1,6}", value
        )
        is None
    ):
        raise RuntimeError("catalog_healthcheck_duration_invalid")
    scales = {
        "ns": 1,
        "us": 1000,
        "ms": 10**6,
        "s": 10**9,
        "m": 60 * 10**9,
        "h": 3600 * 10**9,
    }
    total, previous_scale = 0, 3600 * 10**9 + 1
    for number, unit in re.findall(r"([0-9]+)(ns|us|ms|s|m|h)", value):
        scale = scales[unit]
        if scale >= previous_scale:
            raise RuntimeError("catalog_healthcheck_duration_invalid")
        total += int(number) * scale
        if total > 2**63 - 1:
            raise RuntimeError("catalog_healthcheck_duration_invalid")
        previous_scale = scale
    return total
