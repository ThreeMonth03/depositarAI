"""Stop recorded product runtimes and retire their state records.

A new revision replaces the live one by stopping the gateway, stopping the
old release (and the old inference when its recipe changed), then running
the ordinary start-release, prepare-gateway and activate-gateway steps.
Rolling back is the same sequence from the previous operator checkout.

Each stop removes only containers and networks that Docker labels with one
recorded Compose project, after proving that nothing routed or attached
still depends on them. The state records then move under ``retired/``, so
the evidence is kept and later starts see clean slots. The caller holds the
product lock and the operation receipt.
"""

from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from search.operations.config import ProductConfig
from search.operations.deployment import composition, inference
from search.operations.deployment import runtime_docker
from search.operations.deployment.gateway import bindings
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import controller as release
from search.operations.deployment.restart import epoch as runtime_epoch
from search.operations.shared import persistent_usage, private_io
from search.operations.state import (
    MAX_BYTES,
    ROUTING_OPERATIONS,
    StateStore,
    named_operation_receipts,
)

RETIRED = "retired"
ENTRY = re.compile(
    r"(?P<index>[0-9]{4})-(?:gateway|release|inference|receipts|switch)"
)
MAX_RETIRED = 9999
DOCKER_SECONDS = 300
DRAIN_SECONDS = 2
GATEWAY_INGRESS = composition.GATEWAY_PROJECT + "_ingress"
_PREFIX = "depositar-ai-"

ERROR_CODES = frozenset(
    "teardown_" + code
    for code in (
        "failed",
        "product_state_invalid",
        "gateway_absent",
        "release_unknown",
        "release_routed",
        "inference_unknown",
        "inference_clients_attached",
        "inventory_changed",
        "network_changed",
        "network_shared",
        "retired_state_invalid",
        "retired_capacity",
        "receipt_recovery_required",
        "release_previous",
        "rollback_not_open",
        "switch_open",
    )
)


class TeardownError(ValueError):
    """A stop precondition failed; ``args[0]`` is a closed code."""


def _require(condition, code):
    if not condition:
        raise TeardownError("teardown_" + code)


def _guard(function):
    """Map unexpected local or Docker failures to one closed code."""

    def run(config, store, *arguments, **options):
        _require(
            isinstance(config, ProductConfig)
            and isinstance(store, StateStore)
            and store.root == config.state_root
            and os.geteuid() != 0,
            "product_state_invalid",
        )
        try:
            return function(config, store, *arguments, **options)
        except TeardownError:
            raise
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RecursionError,
            OverflowError,
            subprocess.SubprocessError,
        ):
            raise TeardownError("teardown_failed") from None

    run.__name__ = function.__name__
    run.__doc__ = function.__doc__
    return run


class _Docker:
    """A bounded Docker client in a private, empty configuration directory."""

    def __init__(self, runner, *, deadline=None):
        self.runner = runner
        self.deadline = deadline

    def __enter__(self):
        self._directory = tempfile.TemporaryDirectory(
            prefix="depositar-teardown-"
        )
        client = Path(self._directory.name)
        deadline = self.deadline
        return runtime_docker.Docker(
            client,
            self.runner,
            deadline=(
                time.monotonic() + DOCKER_SECONDS
                if deadline is None
                else deadline
            ),
            max_commands=64,
        )

    def __exit__(self, *_details):
        self._directory.cleanup()


def _network(docker, name, project):
    rows = image_build._json(docker.call(["network", "inspect", name]))
    _require(
        type(rows) is list
        and len(rows) == 1
        and type(rows[0]) is dict
        and rows[0].get("Name") == name
        and type(rows[0].get("Id")) is str
        and (rows[0].get("Labels") or {}).get("com.docker.compose.project")
        == project,
        "network_changed",
    )
    return rows[0]


def drain_gateway(docker, gateway_id):
    """Stop a gateway with a bounded grace period for in-flight requests."""
    docker.call(
        ["stop", "--time", str(DRAIN_SECONDS), gateway_id],
        timeout=DRAIN_SECONDS + 5,
    )


def _try_gateway_drain(docker, gateway_id):
    # Teardown is the last resort when normal switch recovery cannot run.
    try:
        drain_gateway(docker, gateway_id)
    except runtime_docker.InferenceError as error:
        if str(error) not in {
            "inference_command_failed",
            "inference_command_timeout",
        }:
            raise


def removal_inventory(
    docker,
    project,
    *,
    networks,
    max_containers,
    in_use_code="network_shared",
    retiring_clients=(),
):
    """Prove ownership and that all current clients will be detached first."""
    ids, names = runtime_docker.project_inventory(docker, project)
    _require(
        len(ids) <= max_containers and names <= set(networks),
        "inventory_changed",
    )
    owned = []
    for name in sorted(names):
        row = _network(docker, name, project)
        # A container of another project (for example the gateway on a
        # release's website network) means the project is still in use.
        _require(
            runtime_docker.network_references(docker, row)
            <= set(ids).union(retiring_clients),
            in_use_code,
        )
        owned.append((name, row["Id"]))
    return ids, owned


def _remove_project(
    docker,
    project,
    *,
    networks,
    max_containers,
    in_use_code="network_shared",
    before_remove=None,
):
    """Remove one project's containers, then its now-empty networks."""
    ids, owned = removal_inventory(
        docker,
        project,
        networks=networks,
        max_containers=max_containers,
        in_use_code=in_use_code,
    )
    if before_remove is not None:
        before_remove(ids, owned)
    for identifier in ids:
        if project == composition.GATEWAY_PROJECT:
            _try_gateway_drain(docker, identifier)
        docker.call(["rm", "--force", identifier], timeout=60)
    for name, identifier in owned:
        row = _network(docker, name, project)
        _require(
            row["Id"] == identifier
            and not runtime_docker.network_references(docker, row),
            "network_shared",
        )
        docker.call(["network", "rm", identifier])
    _require(
        runtime_docker.project_inventory(docker, project) == ([], set()),
        "inventory_changed",
    )
    return {
        "project": project,
        "container_ids": sorted(ids),
        "network_ids": sorted(identifier for _name, identifier in owned),
    }


def _retired_entries(parent, *, reserve):
    names = os.listdir(parent)
    matches = [ENTRY.fullmatch(name) for name in names]
    _require(all(matches), "retired_state_invalid")
    indexes = {int(match["index"]) for match in matches}
    latest = max(indexes, default=0)
    _require(
        len(indexes) == len(names)
        and 0 not in indexes
        and latest + reserve <= MAX_RETIRED,
        "retired_state_invalid",
    )
    return latest + 1, names


def verify_retired(store, *, reserve, deadline=None):
    """Prove retirement capacity and completed entries without writing."""
    try:
        parent = private_io.open_child_directory(store.fd, RETIRED)
    except FileNotFoundError:
        _require(RETIRED not in os.listdir(store.fd), "retired_state_invalid")
        return
    try:
        _require(
            os.fstat(parent).st_dev == os.fstat(store.fd).st_dev
            and not os.fstatvfs(parent).f_flag & os.ST_RDONLY,
            "retired_state_invalid",
        )
        _, names = _retired_entries(parent, reserve=reserve)
        for name in names:
            _check_deadline(deadline)
            _verify_retirement(parent, name)
        private_io.verify_directory(parent, store.root / RETIRED)
    finally:
        os.close(parent)


def _verify_retirement(parent, name):
    fd = private_io.open_child_directory(parent, name)
    try:
        seal = image_build._record(fd, "retired.json")
        _require(
            seal["schema_version"] == 1 and seal["kind"] == name[5:],
            "retired_state_invalid",
        )
    finally:
        os.close(fd)


def _open_retired(store):
    """Create the next ``retired/NNNN-kind`` index without reusing one."""
    parent = private_io.open_child_directory(
        store.fd, RETIRED, create=RETIRED not in os.listdir(store.fd)
    )
    try:
        index, _ = _retired_entries(parent, reserve=1)
        private_io.verify_directory(parent, store.root / RETIRED)
    except BaseException:
        os.close(parent)
        raise
    return parent, index


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise TeardownError("teardown_failed")


def _retire(store, kind, moves, record, *, deadline=None):
    """Move state entries under ``retired/NNNN-kind`` and seal the record.

    :param moves: ``(source_fd, name)`` pairs to move; directories keep
        their contents.
    """
    require_retirement_capacity(store, moves, deadline=deadline)
    _check_deadline(deadline)
    parent, index = _open_retired(store)
    name = f"{index:04d}-{kind}"
    try:
        entry = private_io.open_child_directory(parent, name, create=True)
        try:
            seal(entry, kind, moves, record)
        finally:
            os.close(entry)
        os.fsync(parent)
    finally:
        os.close(parent)
    return RETIRED + "/" + name


def require_retirement_capacity(store, moves, *, pending=0, deadline=None):
    """Reserve space before changing a service that will retire state."""
    used = persistent_usage.directory_bytes(
        store.fd, (RETIRED,), allocated=True, deadline=deadline
    )
    incoming = sum(
        persistent_usage.directory_bytes(
            fd, (name,), allocated=True, deadline=deadline
        )
        for fd, name in moves
    )
    reserve = persistent_usage.publication_bytes(store.fd, MAX_BYTES, pending)
    _require(
        used + incoming + reserve <= persistent_usage.RETIRED_BYTES,
        "retired_capacity",
    )


def seal(entry, kind, moves, record):
    """Move entries into an open retirement entry, then write its record.

    An entry without ``retired.json`` is therefore one whose moves were
    interrupted.
    """
    for source_fd, item in moves:
        os.rename(item, item, src_dir_fd=source_fd, dst_dir_fd=entry)
        os.fsync(source_fd)
    os.fsync(entry)
    private_io.write_json(
        entry,
        "retired.json",
        {"schema_version": 1, "kind": kind, **record},
        max_bytes=MAX_BYTES,
    )


def _read_optional(store, name):
    try:
        return store.read(name)
    except FileNotFoundError:
        return None


def _project_name(value):
    return value.get("project") if type(value) is dict else None


@_guard
def stop_gateway(config, store, *, docker_runner=None):
    """Stop the gateway and retire its state with the active pointer.

    Give in-flight requests up to two seconds before removing the container.
    The activation and switch receipts that justified this or an earlier
    pointer move with it, so status and later first activations see no
    dangling activation. A standby binding means nothing without a routed
    one and moves too. So does an interrupted switch's journal: this is its
    recovery, after which the outage order starts over.
    """
    names = set(os.listdir(store.fd))
    gateway_state = (
        bindings.ROUTED,
        bindings.STANDBY,
        bindings.JOURNAL,
        "active.json",
    )
    _require(names & set(gateway_state), "gateway_absent")
    active = _read_optional(store, "active.json")
    moves = [(store.fd, item) for item in gateway_state if item in names]
    if type(active) is dict:
        for receipt in sorted(os.listdir(store.fd)):
            if not receipt.startswith("op-"):
                continue
            value = store.read(receipt)
            if (
                value.get("operation") in ROUTING_OPERATIONS
                and value.get("status") == "staged"
            ):
                moves.append((store.fd, receipt))
    require_retirement_capacity(store, moves)
    with _Docker(docker_runner) as docker:
        removed = _remove_project(
            docker,
            composition.GATEWAY_PROJECT,
            networks={
                GATEWAY_INGRESS,
                composition.GATEWAY_PROJECT + "_private",
            },
            max_containers=1,
        )
    retired = _retire(
        store,
        "gateway",
        moves,
        {"removed": removed, "active": active},
    )
    return {
        "schema_version": 1,
        "status": "gateway_stopped",
        "active_changed": "active.json" in names,
        "activation_performed": False,
        "retired": retired,
        "removed": removed,
    }


def _routed_release_projects(store):
    projects = set()
    active = _read_optional(store, "active.json")
    if type(active) is dict:
        projects.add(active.get("release_project"))
    if "gateway" in os.listdir(store.fd):
        gateway = private_io.open_child_directory(store.fd, "gateway")
        try:
            if "intent.json" in os.listdir(gateway):
                intent = image_build._record(gateway, "intent.json")
                projects.add(intent.get("release_project"))
        finally:
            os.close(gateway)
    return projects


def _verify_failed_warmup(store, parent, target, ids, owned):
    """Prove the failed start still owns the unrouted slot and inventory."""
    store.verify_lock()
    path = store.root / "releases"
    private_io.verify_directory(parent, path)
    project = _PREFIX + target.slot
    standby = bindings.standby_release(store)
    _require(
        bindings.JOURNAL not in os.listdir(store.fd)
        and project not in _routed_release_projects(store)
        and _project_name(_read_optional(store, "release-candidate.json"))
        != project
        and (standby is None or standby["release_project"] != project),
        "release_routed",
    )
    slot_fd = private_io.open_child_directory(parent, target.slot)
    try:
        info = os.fstat(slot_fd)
        _require(
            (info.st_dev, info.st_ino) == (target.device, target.inode)
            and set(os.listdir(slot_fd)) == set(target.records)
            and all(
                private_io.canonical(image_build._record(slot_fd, name))
                == private_io.canonical(value)
                for name, value in target.records.items()
            ),
            "inventory_changed",
        )
        private_io.verify_directory(slot_fd, path / target.slot)
    finally:
        os.close(slot_fd)
    _require(
        set(ids) == target.container_ids and dict(owned) == target.networks,
        "inventory_changed",
    )


def _remove_release_runtime(
    store, parent, project, owned, runner, failed_warmup, deadline
):
    before_remove = None
    if failed_warmup is not None:
        verify_retired(store, reserve=1, deadline=deadline)

        def before_remove(ids, networks):
            _verify_failed_warmup(store, parent, failed_warmup, ids, networks)

    _check_deadline(deadline)
    client = (
        _Docker(runner)
        if deadline is None
        else _Docker(runner, deadline=deadline)
    )
    with client as docker:
        return _remove_project(
            docker,
            project,
            networks=owned,
            max_containers=3,
            before_remove=before_remove,
        )


@_guard
def stop_release(
    config,
    store,
    slot,
    *,
    docker_runner=None,
    end_rollback=False,
    failed_warmup=None,
    deadline=None,
):
    """Stop one release that neither the gateway nor the pointer routes.

    The previous release of the last switch stops only with
    ``end_rollback``: that ends the window in which a switch from its
    checkout returns the site to it.
    """
    _require(
        type(slot) is str and release.SLOT.fullmatch(slot) is not None,
        "release_unknown",
    )
    _check_deadline(deadline)
    names = set(os.listdir(store.fd))
    _require(bindings.JOURNAL not in names, "switch_open")
    _require("releases" in names, "release_unknown")
    project = _PREFIX + slot
    _require(project not in _routed_release_projects(store), "release_routed")
    standby = bindings.standby_release(store)
    owns_standby = (
        standby is not None and standby["release_project"] == project
    )
    previous = owns_standby and bindings.standby_is_previous(store)
    _require(not previous or end_rollback, "release_previous")
    _require(previous or not end_rollback, "rollback_not_open")
    parent = private_io.open_child_directory(store.fd, "releases")
    try:
        _require(slot in os.listdir(parent), "release_unknown")
        slot_fd = private_io.open_child_directory(parent, slot)
        try:
            compose = image_build._record(slot_fd, "compose.json")
        finally:
            os.close(slot_fd)
        _require(compose.get("name") == project, "release_unknown")
        owned = {
            value["name"]
            for value in compose["networks"].values()
            if value.get("external") is not True
        }
        moves = [(parent, slot)]
        if _project_name(_read_optional(store, "release-candidate.json")) == (
            project
        ):
            moves.append((store.fd, "release-candidate.json"))
        if owns_standby:
            # The binding prepared for this release can never be routed now.
            moves.append((store.fd, bindings.STANDBY))
        require_retirement_capacity(store, moves, deadline=deadline)
        removed = _remove_release_runtime(
            store,
            parent,
            project,
            owned,
            docker_runner,
            failed_warmup,
            deadline,
        )
        retired = _retire(
            store, "release", moves, {"removed": removed}, deadline=deadline
        )
    finally:
        os.close(parent)
    return {
        "schema_version": 1,
        "status": "release_stopped",
        "active_changed": False,
        "retired": retired,
        "removed": removed,
    }


@_guard
def stop_inference(config, store, slot, *, docker_runner=None):
    """Stop one inference project that has no attached client."""
    _require(
        type(slot) is str and inference.SLOT.fullmatch(slot) is not None,
        "inference_unknown",
    )
    _require("inference" in os.listdir(store.fd), "inference_unknown")
    project = _PREFIX + slot
    parent = private_io.open_child_directory(store.fd, "inference")
    try:
        _require(slot in os.listdir(parent), "inference_unknown")
        slot_fd = private_io.open_child_directory(parent, slot)
        try:
            compose = image_build._record(slot_fd, "compose.json")
        finally:
            os.close(slot_fd)
        _require(compose.get("name") == project, "inference_unknown")
        owned = {value["name"] for value in compose["networks"].values()}
        moves = [(parent, slot)]
        if _project_name(
            _read_optional(store, "inference-candidate.json")
        ) == (project):
            moves.append((store.fd, "inference-candidate.json"))
        require_retirement_capacity(store, moves)
        with _Docker(docker_runner) as docker:
            removed = _remove_project(
                docker,
                project,
                networks=owned,
                max_containers=3,
                in_use_code="inference_clients_attached",
            )
        retired = _retire(store, "inference", moves, {"removed": removed})
    finally:
        os.close(parent)
    return {
        "schema_version": 1,
        "status": "inference_stopped",
        "active_changed": False,
        "retired": retired,
        "removed": removed,
    }


@_guard
def retire_receipts(config, store, *, acknowledge_refresh=False):
    """Archive finished and acknowledged failed operation receipts.

    A started receipt still means an interrupted operation, so nothing moves
    while one exists. Receipts that other commands read as evidence stay:
    the activation receipt behind the current pointer, every prepare-secrets
    receipt (it forbids silently regenerating a lost API key) and the import
    receipts of the current candidate (they let staging skip a re-import).
    Runtime epochs move with them, except the completed one in force.
    Manual acknowledgment also archives the refresh summary for a failure
    that requires recovery.
    """
    receipts = named_operation_receipts(store)
    _require(
        all(value["status"] != "started" for value in receipts.values()),
        "receipt_recovery_required",
    )
    active = _read_optional(store, "active.json")
    candidate = _read_optional(store, "candidate.json")

    def same(value, record, revision_key):
        return (
            type(record) is dict
            and value["status"] == "staged"
            and value.get("bundle_id") == record.get("bundle_id")
            and value.get("manifest_sha256") == record.get("manifest_sha256")
            and (
                revision_key is None
                or value["source_revision"] == record.get(revision_key)
            )
        )

    def keeps(value):
        operation = value["operation"]
        return (
            operation == "prepare-secrets"
            or operation in ROUTING_OPERATIONS
            and same(value, active, "revision")
            or operation in {"import-index", "reconcile-index"}
            and same(value, candidate, None)
        )

    moves = [
        (store.fd, name)
        for name, value in receipts.items()
        if not keeps(value)
    ]
    counts = {}
    for _fd, name in moves:
        status = receipts[name]["status"]
        counts[status] = counts.get(status, 0) + 1
    kept = len(receipts) - len(moves)
    moves.extend(
        (store.fd, name)
        for name in sorted(os.listdir(store.fd))
        if re.fullmatch(r"sync-failure-[0-9a-f]{32}\.json", name)
    )
    epochs = runtime_epoch.retirable(store)
    record = {"counts": counts}
    if acknowledge_refresh:
        from search.operations import refresh

        blocked, _warning = refresh.failure_status(refresh.summary(store))
        if blocked:
            moves.append((store.fd, refresh.SUMMARY))
    with ExitStack() as stack:
        if epochs:
            parent = private_io.open_child_directory(
                store.fd, runtime_epoch.ROOT
            )
            stack.callback(os.close, parent)
            moves += [(parent, name) for name in epochs]
            record["runtime_epochs"] = epochs
        retired = _retire(store, "receipts", moves, record) if moves else None
    return {
        "schema_version": 1,
        "status": "receipts_retired",
        "active_changed": False,
        "retired": retired,
        "counts": counts,
        "kept": kept,
        "runtime_epochs_retired": len(epochs),
    }
