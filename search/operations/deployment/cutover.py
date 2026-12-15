"""Observe replacement prerequisites and record the cutover decision."""

from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
import fcntl
from http.client import HTTPSConnection
import os
from pathlib import Path
import re
import ssl
import subprocess
import time
from types import SimpleNamespace

from search.catalog.bundle import CatalogBundle
from search.operations import model_volume
from search.operations.catalog import execution
from search.operations.deployment import (
    composition,
    cutover_catalog,
    edge_tls_config,
    inference,
    inference_runtime,
    runtime_docker,
    session_store,
    teardown,
)
from search.operations.deployment.gateway import activation, bindings
from search.operations.deployment.gateway import runtime as gateway_runtime
from search.operations.deployment.images import build as image_build
from search.operations.deployment.public_entry import preflight as public_entry
from search.operations.deployment.public_entry import modes
from search.operations.deployment.release import controller, peer
from search.operations.deployment.release import runtime as release_runtime
from search.operations.shared import (
    container_logging,
    network_pool,
    private_io,
)
from search.serialization import strict_json
from search.operations.state import (
    ActivationOutcomeError,
    MAX_OPERATIONS,
    OPERATION_BUSY,
    RECOVERY_REQUIRED,
    operation_receipts,
    unmanaged_state_names,
)
from search.operations.withdrawals import observed_at


UPDATE_RECEIPT = "update-preflight.json"
SWITCH_RECEIPT = "switch-preflight.json"
MAX_AGE_SECONDS = 30 * 60
MIN_STATE_BYTES = 128 * 1024**2
MIN_DOCKER_BYTES = 512 * 1024**2
MAX_COMPOSE_INPUT_BYTES = 256 * 1024
COMPOSE_TOO_LARGE = "update_preflight_compose_too_large"
CHECKS = (
    "site_lock",
    "configuration",
    "gpu_ownership",
    "images",
    "networks",
    "disk",
    "retirement",
    "catalog_query",
)
SWITCH_CHECKS = CHECKS[:-2]
_SWITCH_CHECKS = {
    "models_and_runtime_images": "images",
    "gateway_image": "images",
    "gpu_ownership": "gpu_ownership",
    "compose_config": "networks",
    "retained_networks": "networks",
}
ERROR_CODES = frozenset(
    {
        "update_preflight_required",
        "update_preflight_stale",
        "update_preflight_public_entry_attached",
        COMPOSE_TOO_LARGE,
        "update_recovery_catalog_unverified",
        model_volume.CLEANUP_FAILED,
        "inference_gpu_ownership_blocked",
        session_store.PROJECT_COLLISION,
        OPERATION_BUSY,
        RECOVERY_REQUIRED,
    }
    | network_pool.ERROR_CODES
    | {"update_preflight_" + name for name in CHECKS}
)
CHECK_ERRORS = (
    OSError,
    RuntimeError,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    subprocess.SubprocessError,
)


class CutoverError(ValueError):
    """A closed cutover refusal."""


class VmListenerError(ValueError):
    """A fixed diagnostic for a missing or incompatible VM listener."""


class RecoveryReceiptError(ValueError):
    """A failed operation with no route change and an unwritten receipt."""

    def __init__(self, operation_error):
        super().__init__("update_recovery_receipt_write_failed")
        self.operation_error = operation_error


def _restore_time(value):
    if value is None:
        return b"unknown\n"
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None or instant <= datetime.now(timezone.utc):
        raise ValueError("vm_maintenance_restore_time_invalid")
    return (
        instant.astimezone(timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ\n")
        .encode("ascii")
    )


def _verify_vm_maintenance(public_origin, ca_file):
    host, authority, port = edge_tls_config.public_authority(public_origin)
    context = ssl.create_default_context(cafile=ca_file)
    with closing(
        HTTPSConnection(host, port, context=context, timeout=5)
    ) as connection:
        connection.request("GET", "/", headers={"Host": authority})
        with connection.getresponse() as response:
            if (
                response.status != 503
                or response.getheader(edge_tls_config.VM_MAINTENANCE_HEADER)
                != "planned"
                or modes.MAINTENANCE_MARKER not in response.read(8192)
            ):
                raise ValueError("vm_maintenance_not_active")


def _inspect_vm_listener():
    docker = runtime_docker.Docker("/proc/self/fd", None)
    running = docker.call(
        [
            "ps",
            "--quiet",
            "--no-trunc",
            "--filter",
            "label=com.docker.compose.project=depositar-office-edge",
            "--filter",
            "label=com.docker.compose.service=edge",
        ]
    )
    (identifier,) = runtime_docker._container_ids(running)
    inspection = docker.call(
        [
            "container",
            "inspect",
            "--format",
            "[{{json .State.Running}},{{json .Config.Labels}},"
            "{{json .HostConfig}},{{json .Mounts}}]",
            identifier,
        ]
    )
    return identifier, strict_json(inspection)


def _vm_profile(directory, running, labels, host, mounts):
    checkout = Path(labels["com.docker.compose.project.working_dir"])
    expected_mounts = {
        (str(directory.resolve()), edge_tls_config.DIRECTORY),
        (str(checkout / "abuse.js"), "/etc/nginx/abuse.js"),
        (str(checkout / "vm-maintenance.js"), "/etc/nginx/vm-maintenance.js"),
    }
    expected_host = {
        "Runtime": "runc",
        "Privileged": False,
        "ReadonlyRootfs": True,
        "PidsLimit": 32,
        "Memory": 512 * 1024**2,
        "NanoCpus": 500_000_000,
        "CapDrop": ["ALL"],
        "SecurityOpt": ["no-new-privileges:true"],
        "Tmpfs": {"/tmp": edge_tls_config.TMPFS},
    }
    return (
        running is True
        and checkout.is_absolute()
        and all(host.get(key) == value for key, value in expected_host.items())
        and not host.get("CapAdd")
        and len(mounts) == len(expected_mounts)
        and {
            (mount["Source"], mount["Destination"])
            for mount in mounts
            if mount["Type"] == "bind" and mount["RW"] is False
        }
        == expected_mounts
    )


def _verify_vm_listener(directory, *policies):
    try:
        identifier, (running, labels, host, mounts) = _inspect_vm_listener()
        valid = _vm_profile(directory, running, labels, host, mounts)
        logging = host["LogConfig"]
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise VmListenerError("vm_listener_unverified") from error
    if not valid:
        raise VmListenerError("vm_listener_unverified")
    if logging not in tuple(map(container_logging.inspect_config, policies)):
        raise VmListenerError("vm_listener_logging_policy_invalid")
    return identifier


@contextmanager
def _locked_vm_directory(directory):
    fd = private_io.open_directory(directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def vm_switch_gateway(directory, command):
    """Run a host gateway switch with the same verified VM listener."""
    with _locked_vm_directory(directory):
        policies = (
            container_logging.logging_config(),
            *container_logging.EDGE_PREDECESSORS,
        )
        listener = _verify_vm_listener(directory, *policies)
        subprocess.run(command, check=True)
        if _verify_vm_listener(directory, *policies) != listener:
            raise VmListenerError("vm_listener_changed")


def vm_downtime(
    directory,
    public_origin,
    command,
    *,
    restore_at,
    ca_file,
    rollback_to_legacy=False,
):
    """Keep VM maintenance active through stop and verified startup."""
    # An interrupted or failed command leaves its maintenance response active.
    estimate = _restore_time(restore_at)
    name = edge_tls_config.VM_MAINTENANCE_FILE
    with _locked_vm_directory(directory) as fd:
        private_io.write_file(fd, name, estimate, replace=True, max_bytes=32)
        _verify_vm_maintenance(public_origin, ca_file)
        subprocess.run(command, check=True)
        policies = (
            container_logging.EDGE_PREDECESSORS
            if rollback_to_legacy
            else (container_logging.logging_config(),)
        )
        _verify_vm_listener(directory, *policies)
        os.unlink(name, dir_fd=fd)


class _Checks:
    def __init__(self, report, *, preserve):
        self.report = report
        self.preserve = preserve

    @contextmanager
    def checking(self, *names):
        try:
            yield
        except CHECK_ERRORS as error:
            name = names[0]
            check = getattr(error, "check", None)
            if self.preserve and check is not None:
                name = _SWITCH_CHECKS.get(check.value[1], name)
            code = _reason(name, error)
            self.report["checks"][name] = {"status": "blocked", "code": code}
            self.report["reason"] = code
            if code == model_volume.CLEANUP_FAILED:
                self.report["recovery"] = {
                    "reason": code,
                    "helper": error.helper_name,
                    "steps": list(model_volume.CLEANUP_STEPS),
                }
            if self.preserve:
                raise
            raise CutoverError(code) from None
        else:
            self.report["checks"].update(
                (name, {"status": "passed"}) for name in names
            )


def _reason(name, error):
    if error.args == (model_volume.CLEANUP_FAILED,) and getattr(
        error, "helper_name", None
    ):
        return model_volume.CLEANUP_FAILED
    if type(error) is CutoverError and str(error) in ERROR_CODES:
        return str(error)
    if name == "networks" and error.args == (COMPOSE_TOO_LARGE,):
        return COMPOSE_TOO_LARGE
    if name == "gpu_ownership":
        return "inference_gpu_ownership_blocked"
    if isinstance(error, network_pool.NetworkPoolError):
        if str(error) in network_pool.ERROR_CODES:
            return str(error)
    if name == "site_lock" and str(error) in {
        OPERATION_BUSY,
        RECOVERY_REQUIRED,
    }:
        return str(error)
    return "update_preflight_" + name


@contextmanager
def preflight(store, revision, *, kind):
    """Observe the cutover in the caller's lock, then persist its receipt.

    Each check only observes the configuration and host. The receipt is
    written after the checks, before the caller may change any service.
    """
    report = {
        "schema_version": 1,
        "kind": kind,
        "source_revision": revision,
        "started_at": observed_at(time.time()),
        "status": "blocked",
        "active_changed": False,
        "checks": {
            name: {"status": "not_run"}
            for name in (SWITCH_CHECKS if kind == "switch" else CHECKS)
        },
    }
    try:
        yield _Checks(report, preserve=kind == "switch")
        if any(row["status"] != "passed" for row in report["checks"].values()):
            raise CutoverError("update_preflight_required")
        report["status"] = "passed"
    finally:
        report["finished_at"] = observed_at(time.time())
        filename = UPDATE_RECEIPT if kind == "update" else SWITCH_RECEIPT
        store.write(filename, report, replace=True)


def disk_capacity(config, docker):
    """Require writable space for both Docker and operation state."""
    docker_path = image_build._json(
        docker.call(["info", "--format", "{{json .DockerRootDir}}"])
    )
    if type(docker_path) is not str or not Path(docker_path).is_absolute():
        raise CutoverError("update_preflight_disk")
    state = _space(config.state_root, MIN_STATE_BYTES)
    engine = _space(Path(docker_path), MIN_DOCKER_BYTES)
    if state[0] == engine[0] and min(state[1], engine[1]) < (
        MIN_STATE_BYTES + MIN_DOCKER_BYTES
    ):
        raise CutoverError("update_preflight_disk")


def _space(path, minimum):
    info = os.statvfs(path)
    available = info.f_bavail * info.f_frsize
    if (
        available < minimum
        or info.f_flag & os.ST_RDONLY
        or (info.f_files and not info.f_favail)
    ):
        raise CutoverError("update_preflight_disk")
    return path.stat().st_dev, available


def _site_records(store):
    store.verify_lock()
    unmanaged_state_names(store)
    receipts = operation_receipts(store)
    if any(value["status"] == "started" for value in receipts):
        raise CutoverError(RECOVERY_REQUIRED)
    if len(receipts) + 8 > MAX_OPERATIONS:
        raise CutoverError("update_preflight_site_lock")
    store._check_directory()


def _target(config, store, revision, context, current, runtime):
    auth = activation._read_release_authorities(
        config,
        store,
        context,
        runtime.repo,
        revision,
        runtime.source,
        credential_config=runtime.incumbent,
    )
    plans = composition.render_composition(
        config,
        context["plan"],
        composition.QueryBindingPaths.for_catalog(config, context["plan"]),
        revision,
        uid=os.geteuid(),
        gid=os.getegid(),
        inference_source_sha256=auth.source_plan["services"]["reranker"][
            "source_sha256"
        ],
    )
    plan = plans["inference"]
    planned = plan["name"].removeprefix(inference.PROJECT_PREFIX)
    auth.gpu = auth.images
    if planned == current:
        auth.gpu = inference._authority(config, store, auth.source_plan, plan)
    return auth, plans


def _recorded_releases(store, pointer):
    records = []
    standby = bindings.standby_release(store)
    for identity in (pointer, standby):
        if identity is not None:
            records.append(peer._release(store, identity))
    names = {item["compose.json"]["name"] for item in records}
    with ExitStack() as stack:
        fd = private_io.open_child_directory(store.fd, "releases")
        stack.callback(os.close, fd)
        if set(os.listdir(fd)) != {
            name.removeprefix(inference.PROJECT_PREFIX) for name in names
        }:
            raise CutoverError("update_preflight_configuration")
    return records


def _inference_slot(store, current, planned):
    fd = private_io.open_child_directory(store.fd, "inference")
    try:
        name, reused = inference._slot_inventory(fd, planned)
        if set(os.listdir(fd)) != {current} or reused != (name == current):
            raise CutoverError("update_preflight_configuration")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _ownership(config, target, runtime, catalog_model):
    docker, fd, current = target.docker, target.fd, target.current
    proofs = inference._recorded_slot_proofs(docker, fd, current)
    if len(proofs) != len(inference_runtime.SERVICES):
        raise CutoverError("update_preflight_gpu_ownership")
    binds = tuple(
        proof
        for item in target.releases
        for proof in release_runtime.trace_bind_proofs(
            item["compose.json"], item["complete.json"]
        )
    )
    # Observe the whole host. Only the recorded inference project may
    # account for GPUs now. Its clients and bridges are checked separately.
    inference._gpu(
        config,
        proofs,
        runtime.gpu,
        trace_binds=binds,
        target_catalog_model=catalog_model,
    )


def _image_checks(config, docker, context, auth, plans, *, reused_fd):
    source = auth.source_plan
    release_images = controller._images(docker, source, auth.images)
    proof = auth.images["images"]["web-nginx"]
    gateway = activation._gateway_image(
        docker, source, proof, source["revision"]
    )
    # The public peer may intentionally be detached and replaced during this
    # maintenance window. Check the target image contract independently.
    activation.verify_public_images(
        release_images,
        plans["release"],
        plans["gateway"],
        gateway,
    )
    catalog_images = execution.load_images(context)
    for proof in catalog_images.values():
        if docker.inspect(proof["image_id"])["Id"] != proof["image_id"]:
            raise CutoverError("update_preflight_images")
    docker.inspect(session_store.REDIS_IMAGE)
    with inference._verified_models(
        config, deadline=docker.deadline, include_embedding=True
    ) as (models, _verify):
        _, compose, identity = inference._prepare_runtime(
            docker,
            source,
            auth.gpu,
            plans["inference"],
            {role: models[role] for role in ("api", "reranker")},
        )
        if reused_fd is not None:
            name = compose["name"].removeprefix(inference.PROJECT_PREFIX)
            child = private_io.open_child_directory(reused_fd, name)
            try:
                inference._completed_slot(child, identity, compose)
            finally:
                os.close(child)
    return catalog_images


def _compose_check(docker, root, plan):
    """Validate canonical Compose bytes with the plan-specific stdin cap."""
    payload = private_io.canonical(plan)
    if len(payload) > MAX_COMPOSE_INPUT_BYTES:
        raise CutoverError(COMPOSE_TOO_LARGE)
    docker.call(
        [*activation.compose_prefix(root, "-"), "config", "--quiet"],
        input_bytes=payload,
        max_input_bytes=MAX_COMPOSE_INPUT_BYTES,
    )


def _removal(docker, compose, proof, limit, clients):
    recorded = proof["network_ids"]
    owned = {
        policy["name"]: recorded.get(policy["name"], recorded.get(role))
        for role, policy in compose["networks"].items()
        if policy.get("external") is not True
    }
    ids, networks = teardown.removal_inventory(
        docker,
        compose["name"],
        networks=owned,
        max_containers=limit,
        retiring_clients=clients,
    )
    if (
        set(ids) != set(proof["container_ids"].values())
        or dict(networks) != owned
    ):
        raise CutoverError("update_preflight_networks")
    return ids, networks


def _retiring_bridges(
    docker, store, pointer, releases, fd, slot, changes, *, detach_public
):
    gateway, _prepared, proof = peer._gateway(store, pointer)
    native = releases[0]["compose.json"]["x-depositar-plan"].get(
        "native_public"
    )
    entry = public_entry.compatible_running_entry(docker.call, native)
    if entry is not None and not detach_public:
        raise CutoverError("update_preflight_public_entry_attached")
    # Activation attests the routed release alongside the gateway.
    role = gateway_runtime.ROLE
    gateway_proof = dict(
        proof, container_ids={role: proof["container_ids"][role]}
    )
    gateway_ids, bridges = _removal(
        docker,
        gateway,
        gateway_proof,
        1,
        () if entry is None else (entry,),
    )
    release_ids = []
    for item in releases:
        ids, networks = _removal(
            docker, item["compose.json"], item["complete.json"], 3, gateway_ids
        )
        release_ids.extend(ids)
        bridges.extend(networks)
    if changes:
        child = private_io.open_child_directory(fd, slot)
        try:
            compose = image_build._record(child, "compose.json")
            complete = image_build._record(child, "complete.json")
        finally:
            os.close(child)
        _, networks = _removal(docker, compose, complete, 3, release_ids)
        bridges.extend(networks)
    return tuple(identifier for _, identifier in bridges)


def _session_plan(config, docker, release, retiring):
    root = config.state_root / session_store.DIRECTORY
    project = config.session_project
    try:
        existing = session_store.observe_existing(docker, root, project)
    except session_store.SessionStoreError as error:
        raise CutoverError(str(error)) from None
    if existing is None:
        if (root / "identity.json").exists():
            raise CutoverError("update_preflight_configuration")
        return session_store.render(
            root, os.geteuid(), os.getegid(), project=project
        )
    rows, network = existing
    ids = [
        item["complete.json"]["container_ids"]["web"]
        for item in retiring
        if session_store.enabled(item["compose.json"])
    ]
    webs = image_build._json(docker.call(["inspect", *ids])) if ids else []
    session_store.verify(
        release, rows, network, webs, allow_legacy_logging=True
    )
    return None


def _networks(config, docker, plans, retiring, *, changes, releases, sessions):
    fresh = [plans["release"], plans["gateway"]]
    if plans["release"]["name"] not in {
        item["compose.json"]["name"] for item in releases
    }:
        controller._require_no_runtime(docker, plans["release"])
    if changes:
        controller._require_no_runtime(docker, plans["inference"])
        fresh.append(plans["inference"])
    if sessions is not None:
        fresh.append(sessions)
    network_pool.preflight(
        docker.call,
        {
            "networks": {
                f"{plan['name']}/{role}": policy
                for plan in fresh
                for role, policy in plan["networks"].items()
            }
        },
        reserved=network_pool.ingress_reservations(config),
        retiring=retiring,
    )
    for plan in fresh:
        _compose_check(docker, config.state_root, plan)


def _retirement_count(target):
    return 1 + len(target.releases) + target.changes


def _update_identity(config, store, context, target, incumbent):
    return {
        "active_sha256": execution.digest_record(target.pointer),
        "incumbent_config_sha256": execution.digest_record(
            incumbent.to_dict()
        ),
        "staged_sha256": _staged_identity(store),
        "target_config_sha256": execution.digest_record(config.to_dict()),
        "target_compose_sha256": execution.digest_record(
            [context["compose"], target.plans]
        ),
        "target_catalog_sha256": execution.digest_record(target.auth.catalog),
    }


def _update_target(config, store, revision, context, current, stack, runtime):
    pointer = peer.read_pointer(store)
    if pointer is None or bindings.JOURNAL in os.listdir(store.fd):
        raise CutoverError("update_preflight_configuration")
    releases = _recorded_releases(store, pointer)
    auth, plans = _target(config, store, revision, context, current, runtime)
    fd = _inference_slot(store, current, plans["inference"])
    stack.callback(os.close, fd)
    docker, _verify = activation._docker_client(
        stack, runtime.docker, runtime.deadline, 128
    )
    planned = plans["inference"]["name"].removeprefix(inference.PROJECT_PREFIX)
    return SimpleNamespace(
        pointer=pointer,
        releases=releases,
        auth=auth,
        plans=plans,
        fd=fd,
        docker=docker,
        current=current,
        planned=planned,
        changes=current != planned,
    )


def _recheck(config, store, checks, target, runtime, lock, *, detach_public):
    with checks.checking("retirement"):
        teardown.verify_retired(store, reserve=_retirement_count(target))
    with checks.checking("networks"):
        sessions = _session_plan(
            config, target.docker, target.plans["release"], target.releases
        )
        retiring = _retiring_bridges(
            target.docker,
            store,
            target.pointer,
            target.releases,
            target.fd,
            target.current,
            target.changes,
            detach_public=detach_public,
        )
        _networks(
            config,
            target.docker,
            target.plans,
            retiring,
            changes=target.changes,
            releases=target.releases,
            sessions=sessions,
        )
    with checks.checking("gpu_ownership"):
        _ownership(runtime.incumbent, target, runtime, target.catalog_model)
    with checks.checking("site_lock"):
        _site_records(store)
        lock()


def update(
    config,
    store,
    revision,
    checks,
    context,
    current,
    *,
    stack,
    lock,
    runtime,
    detach_public,
    expected,
):
    """Check a target while the caller holds its catalog lock."""
    with checks.checking("configuration"):
        target = _update_target(
            config, store, revision, context, current, stack, runtime
        )
        identity = _update_identity(
            config, store, context, target, runtime.incumbent
        )
        if expected is not None and (
            expected.get("source_revision") != revision
            or any(
                expected.get(key) != value for key, value in identity.items()
            )
        ):
            raise CutoverError("update_preflight_stale")
        checks.report.update(identity)
    with checks.checking("retirement"):
        teardown.verify_retired(store, reserve=_retirement_count(target))
    with checks.checking("images"):
        images = _image_checks(
            config,
            target.docker,
            context,
            target.auth,
            target.plans,
            reused_fd=None if target.changes else target.fd,
        )
    with checks.checking("catalog_query"):
        embedding = cutover_catalog.verify(
            context,
            target.docker,
            target.releases,
            target.auth.catalog,
            images,
            deadline=runtime.deadline,
        )
        target.catalog_model = (
            (embedding, config.model_volume)
            if config.model_volume != runtime.incumbent.model_volume
            and config.model_volume is not None
            else None
        )
    with checks.checking("disk"):
        disk_capacity(config, target.docker)
    with checks.checking("configuration"):
        _record_update(store, checks.report, target)

    def confirm(*, detach_public):
        _recheck(
            config,
            store,
            checks,
            target,
            runtime,
            lock,
            detach_public=detach_public,
        )

    confirm(detach_public=detach_public)
    return confirm


def _record_update(store, report, target):
    lease = target.releases[0]["lease.json"]
    previous_plan = peer.sealed_plan(store.fd, lease)
    report.update(
        previous_revision=target.pointer["revision"],
        previous_release=target.pointer["release_project"],
        previous_inference=target.current,
        target_inference=target.planned,
        previous_catalog=lease["catalog_project"],
        target_release=target.plans["release"]["name"],
        previous_catalog_plan_sha256=execution.digest_record(previous_plan),
        previous_manifest_sha256=target.pointer["manifest_sha256"],
    )


def confirm_update(store, report, confirm):
    """Refuse a newly observed blocker before the first planned stop."""
    try:
        confirm(detach_public=False)
    except CutoverError:
        report.update(status="blocked", finished_at=observed_at(time.time()))
        store.write(UPDATE_RECEIPT, report, replace=True)
        raise


def _staged_identity(store):
    return execution.digest_record(
        [
            store.read(name)
            for name in (
                "candidate.json",
                "index-candidate.json",
                "image-candidate.json",
            )
        ]
    )


def require_update(store):
    """Bind the manual stop to a recent pass for this pointer and candidate."""
    try:
        report = store.read(UPDATE_RECEIPT)
    except FileNotFoundError:
        raise CutoverError("update_preflight_required") from None
    if report.get("status") != "passed" or report.get("cutover_status"):
        raise CutoverError("update_preflight_required")
    try:
        finished = datetime.fromisoformat(report["finished_at"]).timestamp()
        recorded = (
            report["active_sha256"]
            == execution.digest_record(peer.read_pointer(store))
            and report["staged_sha256"] == _staged_identity(store)
            and 0 <= time.time() - finished <= MAX_AGE_SECONDS
        )
    except CHECK_ERRORS:
        recorded = False
    if not recorded:
        raise CutoverError("update_preflight_stale")
    return report


def _recovery(report, step, error):
    gpu = type(error) is runtime_docker.InferenceError and error.args in {
        ("inference_gpu_ownership_blocked",),
        (inference.SLOT_HOLDS_GPU,),
    }
    first = "inspect_failed_product_step"
    reason = "update_recovery_start_failed"
    if gpu:
        first = "inspect_and_clear_gpu_ownership_conflict"
        reason = "update_recovery_gpu_ownership_blocked"
    elif step.startswith("stop-"):
        reason = "update_recovery_stop_failed"
    elif step in {"migrate-model-state", "restore-update-catalog"}:
        reason = "update_recovery_state_change_failed"
    steps = [
        first,
        "stop_only_partial_target_projects",
        "restore_previous_model_marker_if_changed",
        "restore_previous_catalog_selection",
        "stop_unselected_volume_catalog_before_restarting_nfs",
        "restart_previous_inference_release_and_gateway",
        "verify_previous_route_and_restore_public_entry",
    ]
    if report["cutover_status"] == "complete":
        reason = "update_recovery_cleanup_failed"
        steps = ["keep_verified_target_routed", first, "retry_catalog_cleanup"]
    report["recovery"] = {
        "reason": reason,
        "failed_step": step,
        "steps": steps,
    }


def _write_outcome(store, report, changed, *, operation_error=None):
    """Preserve route-change certainty if writing the cutover receipt fails."""
    try:
        store.write(UPDATE_RECEIPT, report, replace=True)
    except Exception as error:
        if changed is not False:
            raise ActivationOutcomeError(active_changed=changed) from error
        if operation_error is not None:
            raise RecoveryReceiptError(operation_error) from error
        raise


@contextmanager
def track_stop(store):
    """Consume the preflight and record the opening of the outage."""
    report = require_update(store)

    def record_intent(receipt):
        intent = dict(report, cutover_status="stopping", stop_receipt=receipt)
        store.write(UPDATE_RECEIPT, intent, replace=True)
        report.update(intent)

    try:
        yield record_intent
    except CHECK_ERRORS as error:
        if report.get("cutover_status") != "stopping":
            raise
        _recovery(report, "stop-gateway", error)
        changed = store._activation_changed
        report.update(
            cutover_status="recovery_required", active_changed=changed
        )
        _write_outcome(store, report, changed)
        if changed is not False:
            raise ActivationOutcomeError(active_changed=changed) from error
        raise
    else:
        report.update(cutover_status="site_offline", active_changed=True)
        _write_outcome(store, report, True)


@contextmanager
def track_step(store, step, *, revision=None, completes=True):
    """Record failures throughout an outage and during subsequent cleanup."""
    if step is None:
        yield
        return
    try:
        report = store.read(UPDATE_RECEIPT)
    except FileNotFoundError:
        report = {}
    state = report.get("cutover_status")
    rollback = state == "recovering"
    expected = report.get(
        "previous_revision" if rollback else "source_revision"
    )
    if not _tracking(state, step, revision, expected):
        yield
        return
    try:
        yield
    except CHECK_ERRORS as error:
        _recovery(report, step, error)
        if state == "site_offline":
            report["cutover_status"] = "recovery_required"
        changed = (
            store._activation_changed if step == "activate-gateway" else False
        )
        if changed is not False and report.get("active_changed") is not True:
            report["active_changed"] = changed
        _write_outcome(store, report, changed, operation_error=error)
        raise
    else:
        if step == "activate-gateway" and completes:
            report.update(
                cutover_status="rolled_back" if rollback else "complete",
                active_changed=True,
            )
            report.pop("recovery", None)
            _write_outcome(store, report, store._activation_changed)


def _tracking(state, step, revision, expected):
    if state == "complete":
        return step == "stop-catalog"
    return (revision is None or revision == expected) and state in {
        "site_offline",
        "recovery_required",
        "recovering",
    }


def restore_catalog(store):
    """Reselect the previous sealed catalog while the product is offline."""
    with _recovery_catalog_check():
        report = store.read(UPDATE_RECEIPT)
        _verify_offline(store, report)
        plan = peer.sealed_plan(
            store.fd,
            {
                "catalog_project": report["previous_catalog"],
                "manifest_sha256": report["previous_manifest_sha256"],
            },
        )
        if (
            execution.digest_record(plan)
            != report["previous_catalog_plan_sha256"]
        ):
            raise ValueError("update_recovery_catalog_plan_changed")
        candidate = _rollback_candidate(store, plan)
    store.write("candidate.json", candidate, replace=True)
    store.write("index-candidate.json", plan, replace=True)
    report["cutover_status"] = "recovering"
    store.write(UPDATE_RECEIPT, report, replace=True)
    return {
        "schema_version": 1,
        "status": "previous_catalog_selected",
        "active_changed": False,
    }


def _verify_offline(store, report):
    _site_records(store)
    if set(os.listdir(store.fd)) & {
        "active.json",
        bindings.ROUTED,
        bindings.STANDBY,
        bindings.JOURNAL,
    }:
        raise ValueError("update_recovery_requires_offline_state")
    status = report.get("cutover_status")
    if status == "stopping":
        # The operation receipt commits before the cutover outcome does.
        name = report.get("stop_receipt")
        if type(name) is not str or not re.fullmatch(
            r"op-[0-9a-f]{32}\.json", name
        ):
            raise ValueError("update_recovery_stop_unverified")
        receipt = store.read(name)
        if (
            receipt["operation"] != "stop-gateway"
            or receipt["status"] != "staged"
            or receipt["active_changed"] is not True
        ):
            raise ValueError("update_recovery_stop_unverified")
        report["active_changed"] = True
    elif status not in {"site_offline", "recovery_required", "recovering"}:
        raise ValueError("update_recovery_requires_offline_state")


@contextmanager
def _recovery_catalog_check():
    try:
        yield
    except CHECK_ERRORS:
        raise CutoverError("update_recovery_catalog_unverified") from None


def _rollback_candidate(store, plan):
    bundle = CatalogBundle.load(
        Path(plan["bundle_path"]),
        expected_manifest_sha256=plan["manifest_sha256"],
    )
    expected = store.root / "cache/bundles" / ("sha256-" + bundle.bundle_id)
    if (
        Path(plan["bundle_path"]) != expected
        or len(bundle.documents) != plan["document_count"]
    ):
        raise ValueError("update_recovery_catalog_bundle_changed")
    return {
        "schema_version": 1,
        "source_revision": plan["revision"],
        "bundle_id": bundle.bundle_id,
        "receipt_path": str(store.root / UPDATE_RECEIPT),
        **{
            key: plan[key]
            for key in ("bundle_path", "manifest_sha256", "document_count")
        },
    }


@contextmanager
def track_switch(store):
    """Record the recovery command when a switch stops with an open journal."""
    try:
        yield
    except CHECK_ERRORS as error:
        if bindings.JOURNAL in os.listdir(store.fd):
            report = store.read(SWITCH_RECEIPT)
            report["recovery"] = {
                "reason": (
                    "update_recovery_gpu_ownership_blocked"
                    if error.args == ("inference_gpu_ownership_blocked",)
                    else "gateway_switch_recovery_required"
                ),
                "steps": [
                    "inspect_switch_journal_and_clear_reported_blocker",
                    "switch-gateway --abort from the operator checkout",
                ],
            }
            store.write(SWITCH_RECEIPT, report, replace=True)
        raise
