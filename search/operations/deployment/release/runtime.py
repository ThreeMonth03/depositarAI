"""Pure proof for the private, three-service CPU release before routing.

The caller authenticates the rendered/sealed Compose, immutable images, source
receipts and catalog lease, holds the operation locks and collects current
unfiltered Docker snapshots. These dictionaries cannot authenticate themselves.
This proof does no IO and grants no gateway, query, GPU or HTTP readiness
claim. The website network must contain precisely these three services;
attaching a gateway is a different future phase and deliberately fails this
profile.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from search.operations import model_mount
from search.operations.catalog import client_lease, policy
from search.operations.deployment import (
    composition,
    process_identity,
    session_store,
    source_bundle,
)
from search.operations.deployment.gpu.contract import TraceBindProof
from search.operations.shared import native_traces, private_io
from search.operations.shared.container_logging import logging_config

SERVICES = frozenset({"web", "conversation-api", "filtered-embedding"})
WEB_COMMAND = (
    "python",
    "-m",
    "uvicorn",
    "search.web.app:create_app",
    "--factory",
    "--host",
    "0.0.0.0",
    "--port",
    "8000",
    "--workers",
    "1",
    "--no-access-log",
    "--no-proxy-headers",
    "--limit-concurrency",
    "32",
    "--timeout-keep-alive",
    "5",
    "--timeout-graceful-shutdown",
    "130",
)
RESOURCE_PROFILES = {
    "web": (1, 512 * 1024**2, 64),
    "filtered-embedding": (8, 8 * 1024**3, 96),
}
EMPTY = (None, [])


def trace_bind_proofs(compose, runtime_proof):
    """Use the verified release plan and its corresponding runtime identity."""
    directory = compose["x-depositar-plan"].get(native_traces.FIELD)
    if runtime_proof is None or directory is None:
        return ()
    return (
        TraceBindProof(
            runtime_proof["container_ids"]["web"],
            compose["services"]["web"]["image"],
            directory,
        ),
    )


class ReleaseRuntimeError(ValueError):
    """Fixed diagnostic codes, without raw Docker evidence or private
    values.
    """


def _integer(value, expected):
    return type(value) is int and value == expected


def _environment(value):
    try:
        return source_bundle.parse_image_environment(value)
    except source_bundle.SourceBundleError:
        raise ReleaseRuntimeError(
            "release_runtime_environment_invalid"
        ) from None


def _closed(value, fields, code):
    if type(value) is not dict or set(value) != fields:
        raise ReleaseRuntimeError(code)
    return value


def _labels(lease, role, source):
    return {
        "org.opencontainers.image.revision": lease["revision"],
        "io.depositar.ai.source.revision": lease["revision"],
        "io.depositar.ai.source.service": role,
        "io.depositar.ai.source.sha256": source,
    }


LEGACY_LOGGING = {
    "driver": "json-file",
    "options": {"max-size": "5m", "max-file": "3"},
}


def preserve_legacy_logging(compose, sealed):
    """Verify historical services against their exact sealed driver."""
    for role, service in compose["services"].items():
        previous = sealed["services"].get(role, {}).get("logging")
        if (
            service.get("logging") == logging_config()
            and previous == LEGACY_LOGGING
        ):
            service["logging"] = previous


def _service_limits(api, web, embedding):
    user = re.fullmatch(
        r"([1-9][0-9]{0,9}):([1-9][0-9]{0,9})", str(api["user"])
    )
    if user is None:
        raise ReleaseRuntimeError("release_runtime_user_plan_invalid")
    uid, gid = user.groups()
    common_tmpfs = "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"
    for role, service in (("web", web), ("filtered-embedding", embedding)):
        cpus, memory, pids = RESOURCE_PROFILES[role]
        tmpfs = [common_tmpfs]
        if role == "filtered-embedding":
            tmpfs.append(
                f"/.ollama:rw,noexec,nosuid,nodev,size=16m,mode=0700,uid={uid},gid={gid}"
            )
        if (
            service["user"] != api["user"]
            or service["init"] is not True
            or service["restart"] != "unless-stopped"
            or service["runtime"] != "runc"
            or service["read_only"] is not True
            or service["cap_drop"] != ["ALL"]
            or service["security_opt"] != ["no-new-privileges:true"]
            or not _integer(service["cpus"], cpus)
            or policy._memory_bytes(service["mem_limit"]) != memory
            or policy._memory_bytes(service["memswap_limit"]) != memory
            or not _integer(service["pids_limit"], pids)
            or service["logging"] not in (logging_config(), LEGACY_LOGGING)
            or policy._tmpfs(service["tmpfs"]) != policy._tmpfs(tmpfs)
            or type(service["image"]) is not str
            or policy.IMAGE_ID.fullmatch(service["image"]) is None
        ):
            raise ReleaseRuntimeError("release_runtime_resource_plan_invalid")
        health = {
            "test": api["healthcheck"]["test"]
            if role == "web"
            else ["CMD", "ollama", "list"],
            "interval": "20s",
            "timeout": "5s",
            "retries": 5,
            "start_period": "0s",
        }
        if private_io.canonical(
            service["healthcheck"]
        ) != private_io.canonical(health):
            raise ReleaseRuntimeError("release_runtime_health_plan_invalid")


def _trace_input_path(value):
    if type(value) is not str or "\x00" in value:
        raise ReleaseRuntimeError("release_runtime_mount_plan_invalid")
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts or str(path) != value:
        raise ReleaseRuntimeError("release_runtime_mount_plan_invalid")
    return path


def _trace_plan(compose, state_root, environment, volumes):
    plan = compose["x-depositar-plan"]
    if native_traces.FIELD not in plan:
        return
    if state_root is None:
        raise ReleaseRuntimeError("release_runtime_service_plan_invalid")
    inputs = plan.get(native_traces.INPUTS, [])
    if type(inputs) is not list or len(inputs) > 32:
        raise ReleaseRuntimeError("release_runtime_mount_plan_invalid")
    # Include any additional BFF bind sources already added by its profile.
    protected = (
        state_root,
        *(_trace_input_path(path) for path in inputs),
        *(client_lease._path(mount["source"]) for mount in volumes),
    )
    public = plan.get("native_public")
    if public is not None:
        protected += (_trace_input_path(public["tls_directory"]),)
    directory = plan[native_traces.FIELD]
    try:
        native_traces.require_separate(
            native_traces.source_path(directory), protected
        )
        native_traces.configure(directory, environment, volumes)
    except ValueError:
        raise ReleaseRuntimeError(
            "release_runtime_mount_plan_invalid"
        ) from None


def _web_plan(compose, lease, web, api):
    project = compose["name"]
    networks = {"website": {"aliases": [project + "-web"]}}
    environment = {
        "WEB_ORIGIN": "http://127.0.0.1:18083",
        "WEB_UPSTREAM": "http://conversation-api:8000",
        "NVIDIA_VISIBLE_DEVICES": "void",
    }
    api_key = next(
        mount
        for mount in api["volumes"]
        if mount["target"] == "/run/secrets/api_key"
    )
    volumes = [api_key]
    state_root = None
    if session_store.enabled(compose):
        networks["sessions"] = {}
        environment.update(session_store.web_environment())
        state_root = PurePosixPath(api_key["source"]).parents[1]
        volumes.append(session_store.web_mount(state_root))
    plan = compose["x-depositar-plan"]
    if "site_notice" in plan:
        if plan["site_notice"] is not True or state_root is None:
            raise ReleaseRuntimeError("release_runtime_mount_plan_invalid")
        volumes.append(composition.notice_mount(state_root))
    composition.native_public_web(
        compose["x-depositar-plan"].get("native_public"), environment, volumes
    )
    _trace_plan(compose, state_root, environment, volumes)
    source = web["labels"].get("io.depositar.ai.source.sha256")
    if (
        type(source) is not str
        or source_bundle.DIGEST.fullmatch(source) is None
        or web["labels"] != _labels(lease, "web", source)
        or web["networks"] != networks
        or web["environment"] != environment
    ):
        raise ReleaseRuntimeError("release_runtime_service_plan_invalid")
    if web["volumes"] != volumes:
        raise ReleaseRuntimeError("release_runtime_mount_plan_invalid")


def _legacy_embedding(compose):
    from search.operations.catalog.reuse import LEGACY_MANIFEST, LEGACY_MODEL

    return compose["x-depositar-plan"].get("embedding") == {
        "model": LEGACY_MODEL,
        "manifest_sha256": LEGACY_MANIFEST,
        "dimensions": 768,
    }


def preserve_legacy_embedding(compose, sealed):
    """Reproduce a previously sealed release's embedding profile."""
    service = compose["services"]["filtered-embedding"]
    if "cpu_shares" not in sealed["services"]["filtered-embedding"]:
        service.pop("cpu_shares", None)
    if _legacy_embedding(sealed):
        compose["x-depositar-plan"]["embedding"] = sealed["x-depositar-plan"][
            "embedding"
        ]
        service["environment"].pop("OLLAMA_NOPRUNE", None)


def _embedding_plan(embedding, definitions=None, *, legacy=False):
    if (
        embedding.get("cpu_shares", composition.LIVE_INFERENCE_CPU_SHARES)
        != composition.LIVE_INFERENCE_CPU_SHARES
        or embedding["networks"] != ["website"]
        or embedding["command"] != ["serve"]
        or embedding["environment"]
        != {
            "OLLAMA_HOST": "0.0.0.0:11434",
            "OLLAMA_MODELS": "/models",
            "OLLAMA_NUM_PARALLEL": "1",
            "OLLAMA_MAX_LOADED_MODELS": "1",
            "OLLAMA_MAX_QUEUE": "1",
            "OLLAMA_NO_CLOUD": "1",
            **({} if legacy else {"OLLAMA_NOPRUNE": "1"}),
            "CUDA_VISIBLE_DEVICES": "-1",
            "NVIDIA_VISIBLE_DEVICES": "void",
        }
    ):
        raise ReleaseRuntimeError("release_runtime_service_plan_invalid")
    volumes = embedding["volumes"]
    if type(volumes) is not list or len(volumes) != 1:
        raise ReleaseRuntimeError("release_runtime_mount_plan_invalid")
    if definitions is not None:
        mount = volumes[0]
        if not model_mount.is_model_mount(
            mount, "embedding", "/models"
        ) or definitions != model_mount.compose_volumes(mount["source"]):
            raise ReleaseRuntimeError("release_runtime_mount_plan_invalid")
        return
    mount = _closed(
        volumes[0],
        {"type", "source", "target", "read_only", "bind"},
        "release_runtime_mount_plan_invalid",
    )
    # Model-root provenance is a host receipt/configuration obligation. Here
    # the
    # exact canonical path and readonly bind are closed and compared to Docker.
    client_lease._path(mount["source"])
    if (
        mount["type"] != "bind"
        or mount["target"] != "/models"
        or mount["read_only"] is not True
        or type(mount["bind"]) is not dict
        or set(mount["bind"]) != {"create_host_path"}
        or mount["bind"]["create_host_path"] is not False
    ):
        raise ReleaseRuntimeError("release_runtime_mount_plan_invalid")


def _plan(compose, lease):
    """Close the other two renderer profiles; the lease checker closes API."""
    api = compose["services"]["conversation-api"]
    web = _closed(
        compose["services"]["web"],
        client_lease.API_FIELDS,
        "release_runtime_web_plan_invalid",
    )
    embedding = compose["services"]["filtered-embedding"]
    embedding_fields = client_lease.API_FIELDS - {"labels"} | {"command"}
    if type(embedding) is dict and "cpu_shares" in embedding:
        embedding_fields |= {"cpu_shares"}
    _closed(
        embedding, embedding_fields, "release_runtime_embedding_plan_invalid"
    )
    _service_limits(api, web, embedding)
    _web_plan(compose, lease, web, api)
    _embedding_plan(
        embedding, compose.get("volumes"), legacy=_legacy_embedding(compose)
    )


def _healthy(state, starting):
    health = state.get("Health", {})
    if health.get("Status") == "healthy":
        return True
    # Docker has run no check yet: a failure inside the start period would
    # leave the status and streak alone but add a log entry.
    return (
        starting
        and health.get("Status") == "starting"
        and _integer(health.get("FailingStreak"), 0)
        and health.get("Log") == []
    )


def _running(row, *, starting=False):
    """Bind healthy observations to one process start, including the API.

    ``starting`` also accepts a container on which Docker has run no
    health check yet; the caller must have run that check's command in the
    container and seen it pass.
    """
    state, host, config = row["State"], row["HostConfig"], row["Config"]
    if (
        config.get("StdinOnce") is not False
        or not policy._private_namespaces(host)
        or state.get("Running") is not True
        or state.get("Paused") is not False
        or state.get("Restarting") is not False
        or state.get("Dead") is not False
        or state.get("OOMKilled") is not False
        or not _healthy(state, starting)
        or type(state.get("Pid")) is not int
        or state["Pid"] <= 0
        or not _integer(row.get("RestartCount"), 0)
        or type(state.get("StartedAt")) is not str
        or not state["StartedAt"]
    ):
        raise ReleaseRuntimeError("release_runtime_process_changed")


def _runtime_resources(row, service, profile):
    host, config = row["HostConfig"], row["Config"]
    cpus, memory, pids = profile
    if (
        config.get("User") != service["user"]
        or config.get("Tty") is not False
        or config.get("OpenStdin") is not False
        or host.get("ReadonlyRootfs") is not True
        or host.get("Privileged") is not False
        or host.get("AutoRemove") is not False
        or host.get("Init") is not True
        or host.get("Annotations") not in (None, {})
        or any(
            host.get(key) not in EMPTY
            for key in (
                "DeviceRequests",
                "Devices",
                "DeviceCgroupRules",
                "CapAdd",
                "VolumesFrom",
                "Links",
                "ExtraHosts",
                "Dns",
                "DnsOptions",
                "DnsSearch",
            )
        )
        or host.get("CapDrop") != ["ALL"]
        or host.get("SecurityOpt") != ["no-new-privileges:true"]
        or host.get("CgroupnsMode", "") not in {"", "private"}
        or not _integer(host.get("NanoCpus"), cpus * 10**9)
        or not _integer(host.get("CpuShares", 0), service.get("cpu_shares", 0))
        or policy._memory_bytes(host.get("Memory")) != memory
        or policy._memory_bytes(host.get("MemorySwap")) != memory
        or not _integer(host.get("PidsLimit"), pids)
        or host.get("RestartPolicy")
        != {"Name": service["restart"], "MaximumRetryCount": 0}
        or host.get("LogConfig")
        != {
            "Type": service["logging"]["driver"],
            "Config": service["logging"]["options"],
        }
        or policy._tmpfs(host.get("Tmpfs")) != policy._tmpfs(service["tmpfs"])
        or policy._ulimits(host.get("Ulimits") or []) != {}
    ):
        raise ReleaseRuntimeError("release_runtime_resource_policy_changed")
    health, approved = config.get("Healthcheck"), service["healthcheck"]
    if (
        type(health) is not dict
        or health.get("Disable", False) is not False
        or health.get("Test") != approved["test"]
        or not _integer(health.get("Retries"), approved["retries"])
        or any(
            not _integer(
                health.get(actual, 0),
                policy._duration(approved.get(key, "0s")),
            )
            for actual, key in (
                ("Interval", "interval"),
                ("Timeout", "timeout"),
                ("StartPeriod", "start_period"),
                ("StartInterval", "start_interval"),
            )
        )
    ):
        raise ReleaseRuntimeError("release_runtime_healthcheck_changed")


def _resources(row, service, role):
    _runtime_resources(row, service, RESOURCE_PROFILES[role])
    for value in (
        row["HostConfig"].get("PortBindings"),
        row["NetworkSettings"].get("Ports"),
    ):
        if type(value) is not dict or any(
            item is not None for item in value.values()
        ):
            raise ReleaseRuntimeError("release_runtime_publishes_port")


def _mounts(row, service):
    mounts = row.get("Mounts")
    if type(mounts) is not list:
        raise ReleaseRuntimeError("release_runtime_mounts_changed")
    binds, temporary = [], []
    for mount in mounts:
        if type(mount) is not dict or type(mount.get("RW")) is not bool:
            raise ReleaseRuntimeError("release_runtime_mounts_changed")
        if mount.get("Type") == "tmpfs":
            if mount.get("RW") is not True:
                raise ReleaseRuntimeError("release_runtime_mounts_changed")
            temporary.append(mount.get("Destination"))
        elif mount.get("Type") == "volume":
            approved = service["volumes"][0]
            if not model_mount.is_model_mount(
                approved, "embedding", "/models"
            ) or not model_mount.matches_mount(
                mount, row["HostConfig"], approved
            ):
                raise ReleaseRuntimeError("release_runtime_mounts_changed")
            binds.append(
                ("volume", mount["Name"], mount["Destination"], False)
            )
        else:
            if mount.get("Propagation") != "rprivate":
                raise ReleaseRuntimeError("release_runtime_mounts_changed")
            binds.append(
                tuple(
                    mount.get(key)
                    for key in ("Type", "Source", "Destination", "RW")
                )
            )
    expected = [
        (
            mount["type"],
            mount["source"],
            mount["target"],
            not mount["read_only"],
        )
        for mount in service["volumes"]
    ]
    if (
        len(binds) != len(expected)
        or set(binds) != set(expected)
        or len(temporary) != len(set(temporary))
        or not set(temporary) <= set(policy._tmpfs(service["tmpfs"]))
    ):
        raise ReleaseRuntimeError("release_runtime_mounts_changed")


def _image_and_command(role, service, image, row, revision):
    config, built = row["Config"], image["Config"]
    _native_public_image(service, built)
    if role in {"web", "conversation-api"}:
        if (
            built.get("Cmd")
            != list(WEB_COMMAND if role == "web" else client_lease.API_COMMAND)
            or built.get("Entrypoint") not in EMPTY
            or built.get("WorkingDir") != "/app"
            or any(
                built.get("Labels", {}).get(key) != value
                for key, value in service["labels"].items()
            )
        ):
            raise ReleaseRuntimeError("release_runtime_image_contract_changed")
    elif built.get("Entrypoint") != ["/bin/ollama"] or built.get("Cmd") != [
        "serve"
    ]:
        raise ReleaseRuntimeError("release_runtime_image_contract_changed")
    if (
        config.get("Cmd") != service.get("command", built.get("Cmd"))
        or config.get("Entrypoint") != built.get("Entrypoint")
        or config.get("WorkingDir", "") != built.get("WorkingDir", "")
        or config.get("StopSignal", "") != built.get("StopSignal", "")
    ):
        raise ReleaseRuntimeError("release_runtime_command_changed")
    environment = _environment(built.get("Env"))
    if role == "web" and any(
        key.startswith("WEB_TRACE_") for key in environment
    ):
        raise ReleaseRuntimeError("release_runtime_image_contract_changed")
    if (
        role != "filtered-embedding"
        and environment.get("SOURCE_REVISION") != revision
    ):
        raise ReleaseRuntimeError("release_runtime_image_revision_changed")
    if _environment(config.get("Env")) != environment | service["environment"]:
        raise ReleaseRuntimeError("release_runtime_environment_changed")


def _native_public_image(service, built):
    if "WEB_NATIVE_PUBLIC_ORIGIN" in service["environment"] and (
        built.get("Labels", {}).get(composition.NATIVE_PUBLIC_LABEL)
        != composition.NATIVE_PUBLIC_VERSION
    ):
        raise ReleaseRuntimeError("release_runtime_public_contract_changed")


def _container_inventory(compose, images, containers):
    """Index the release inventory while preserving row references."""
    if (
        type(images) is not dict
        or set(images) != SERVICES
        or type(containers) is not list
        or len(containers) != 3
    ):
        raise ReleaseRuntimeError("release_runtime_inventory_invalid")
    by_role, seen = {}, set()
    for row in containers:
        if type(row) is not dict or any(
            type(row.get(key)) is not dict
            for key in ("Config", "HostConfig", "State", "NetworkSettings")
        ):
            raise ReleaseRuntimeError("release_runtime_container_invalid")
        labels = row["Config"].get("Labels")
        if type(labels) is not dict:
            raise ReleaseRuntimeError("release_runtime_identity_changed")
        role = labels.get("com.docker.compose.service")
        if (
            role not in SERVICES
            or role in by_role
            or type(row.get("Id")) is not str
            or policy.CONTAINER_ID.fullmatch(row["Id"]) is None
            or row["Id"] in seen
            or labels.get("com.docker.compose.project") != compose["name"]
            or labels.get("com.docker.compose.oneoff") != "False"
        ):
            raise ReleaseRuntimeError("release_runtime_identity_changed")
        by_role[role] = row
        seen.add(row["Id"])
    return by_role, seen


def _release_client(member, validated_clients, seen):
    """Select the client proof and all registered core identities."""
    if validated_clients is None:
        client = client_lease.validate_client_lease(**member)
        core_ids = set(client["core_container_ids"].values())
    else:
        matches = [
            proof
            for evidence, proof in validated_clients
            if evidence == member
        ]
        if len(matches) != 1:
            raise ReleaseRuntimeError("release_runtime_shared_client_changed")
        client = matches[0]
        core_ids = set().union(
            *(
                set(p["core_container_ids"].values())
                for _, p in validated_clients
            )
        )
        other_apis = {p["api_container_id"] for _, p in validated_clients} - {
            client["api_container_id"]
        }
        if seen & other_apis:
            raise ReleaseRuntimeError("release_runtime_identity_collision")
    return client, core_ids


def _attachments(role, row, compose, network_ids):
    website = compose["networks"]["website"]["name"]
    expected = {website}
    if role == "web" and session_store.enabled(compose):
        expected.add(
            session_store.network_name(session_store.release_project(compose))
        )
    attachments = row["NetworkSettings"].get("Networks")
    if (
        row["HostConfig"].get("NetworkMode") not in expected
        or type(attachments) is not dict
        or set(attachments) != expected
        or any(
            type(value) is not dict
            or value.get("NetworkID") != network_ids[name]
            for name, value in attachments.items()
        )
    ):
        raise ReleaseRuntimeError("release_runtime_network_attachment_changed")
    if role == "web":
        aliases = attachments[website].get("Aliases")
        if (
            type(aliases) is not list
            or compose["name"] + "-web" not in aliases
        ):
            raise ReleaseRuntimeError("release_runtime_web_alias_changed")


def _validate_containers(
    compose,
    images,
    containers,
    lease,
    *,
    catalog_identity,
    image_proof,
    image_environment,
    catalog_network,
    validated_clients=None,
):
    """The unchanged CPU capability profile, without a website peer claim."""
    by_role, seen = _container_inventory(compose, images, containers)
    try:
        member = {
            "lease": lease,
            "catalog_identity": catalog_identity,
            "release_compose": compose,
            "image_proof": image_proof,
            "image_environment": image_environment,
            "api_container": by_role["conversation-api"],
            "catalog_network": catalog_network,
        }
        client, core_ids = _release_client(member, validated_clients, seen)
    except client_lease.LeaseError:
        raise ReleaseRuntimeError(
            "release_runtime_client_lease_invalid"
        ) from None
    if seen & core_ids:
        raise ReleaseRuntimeError("release_runtime_identity_collision")
    _plan(compose, lease)
    network_ids = client["network_ids"]
    for role, row in by_role.items():
        service, image = compose["services"][role], images[role]
        if (
            type(image) is not dict
            or type(image.get("Config")) is not dict
            or image.get("Id") != service["image"]
            or row.get("Image") != image["Id"]
            or row["Config"].get("Image") != image["Id"]
            or any(
                row["Config"]["Labels"].get(key) != value
                for key, value in service.get("labels", {}).items()
            )
        ):
            raise ReleaseRuntimeError("release_runtime_image_identity_changed")
        _running(row)
        _image_and_command(role, service, image, row, lease["revision"])
        if role == "conversation-api":
            if _environment(image["Config"]["Env"]) != _environment(
                image_environment
            ):
                raise ReleaseRuntimeError(
                    "release_runtime_api_image_env_changed"
                )
            continue
        _resources(row, service, role)
        _mounts(row, service)
        _attachments(role, row, compose, network_ids)
    return by_role, client


def _proof(by_role, client):
    return {
        "container_ids": {
            role: row["Id"] for role, row in sorted(by_role.items())
        },
        "network_ids": dict(client["network_ids"]),
        "start_identity_sha256": process_identity.start_identity_sha256(
            by_role
        ),
        "lease_sha256": client["lease_sha256"],
    }


def validate_runtime(
    compose,
    images,
    containers,
    networks,
    lease,
    *,
    catalog_identity,
    image_proof,
    image_environment,
    catalog_network,
    shared_clients=None,
):
    """Prove exact CPU release capabilities and pre-gateway website peers.

    ``images`` holds actual Docker image inspections keyed by all three roles.
    The host independently authenticates source/build/registry authority before
    supplying them; matching inspect dictionaries alone is not such authority.
    The API reuses the unchanged catalog ``validate_client_lease`` contract.
    ``networks`` contains the full unfiltered website inspection, optionally
    the other lease networks. Only website peers are proved here; the caller
    must independently verify catalog core, inference and ranking peers without
    filtering. ``catalog_network`` is separately passed unfiltered to the lease
    checker. No gateway is allowed in this pre-activation phase.

    ``shared_clients`` explicitly opts into one or two fully authenticated
    CLIENT_FIELDS evidence records. Validate the entire registered set, then
    require an exact match for this release's lease, plan, image, environment,
    actual API and catalog snapshot. Bare proofs and API ID allowlists do not
    authorize sharing; the default remains the single-client contract.

    Shared private helpers from catalog policy normalize memory, duration,
    tmpfs and namespaces. The API field/path helpers intentionally bind this
    profile to the same renderer contract. No inputs are changed and only fixed
    IDs/digests are returned, never Env, mount paths or arbitrary caller
    fields.
    """
    try:
        if (
            type(images) is not dict
            or set(images) != SERVICES
            or type(containers) is not list
            or len(containers) != 3
            or type(networks) is not list
            or not 1 <= len(networks) <= len(compose["networks"])
        ):
            raise ReleaseRuntimeError("release_runtime_inventory_invalid")
        validated_clients = None
        if shared_clients is not None:
            try:
                proofs = client_lease.validate_clients(shared_clients)
            except client_lease.LeaseError:
                raise ReleaseRuntimeError(
                    "release_runtime_client_lease_invalid"
                ) from None
            validated_clients = list(zip(shared_clients, proofs))
        by_role, client = _validate_containers(
            compose,
            images,
            containers,
            lease,
            catalog_identity=catalog_identity,
            image_proof=image_proof,
            image_environment=image_environment,
            catalog_network=catalog_network,
            validated_clients=validated_clients,
        )
        seen = {row["Id"] for row in by_role.values()}
        website = compose["networks"]["website"]["name"]
        network_ids = client["network_ids"]
        by_network = {}
        for row in networks:
            if (
                type(row) is not dict
                or row.get("Name") not in network_ids
                or row["Name"] in by_network
                or row.get("Id") != network_ids[row["Name"]]
            ):
                raise ReleaseRuntimeError(
                    "release_runtime_network_inventory_changed"
                )
            by_network[row["Name"]] = row
        if website not in by_network:
            raise ReleaseRuntimeError(
                "release_runtime_network_inventory_changed"
            )
        network = by_network[website]
        if (
            network.get("Internal") is not True
            or network.get("Attachable") is not False
            or network.get("Ingress") is not False
            or network.get("Driver") != "bridge"
            or network.get("Scope") != "local"
            or network.get("Labels", {}).get("com.docker.compose.project")
            != compose["name"]
            or network.get("Labels", {}).get("com.docker.compose.network")
            != "website"
            or type(network.get("Containers")) is not dict
            or set(network["Containers"]) != seen
        ):
            raise ReleaseRuntimeError("release_runtime_website_peers_changed")
        return _proof(by_role, client)
    except ReleaseRuntimeError:
        raise
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        raise ReleaseRuntimeError("release_runtime_snapshot_invalid") from None
