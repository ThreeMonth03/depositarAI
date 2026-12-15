"""Replace a stopped session-store runtime while retaining its journal."""

from contextlib import ExitStack
import os
import time

from search.operations.deployment import runtime_docker, session_store as store
from search.operations.deployment.gateway import bindings
from search.operations.deployment.images import build as image_build
from search.operations.deployment.restart import controller as restart
from search.operations.shared import private_io
from search.operations.shared.source_identity import require_clean_revision
from search.operations.state import (
    CATALOG_RETIREMENT,
    locked_state,
    started_receipts,
    unmanaged_state_names,
)


TARGETS = {
    "upgrade": store.REDIS_IMAGE,
    "downgrade": store.PREVIOUS_REDIS_IMAGE,
}
PINS = tuple(TARGETS.values())

ERROR_CODES = frozenset({"session_transition_unverified"})


class SessionTransitionError(ValueError):
    """The transition could not prove the stored Redis capability."""


def _require(condition):
    if not condition:
        raise SessionTransitionError("session_transition_unverified")


def _write(fd, name, value):
    private_io.write_json(
        fd, name, value, replace=True, max_bytes=store.MAX_RECORD_BYTES
    )


def _data_identity(fd):
    data = private_io.open_child_directory(fd, "data")
    try:
        stat = os.fstat(data)
        return [stat.st_dev, stat.st_ino]
    finally:
        os.close(data)


def _inspect(docker, project, network_id):
    ids, networks = store._inventory(docker, project)
    name = store.network_name(project)
    _require(len(ids) <= 1 and networks == {name})
    (network,) = image_build._json(docker.call(["network", "inspect", name]))
    _require(network["Id"] == network_id)
    _require(runtime_docker.network_references(docker, network) <= set(ids))
    store._network(network, set(network["Containers"] or {}), project)
    if not ids:
        return None, network
    (row,) = image_build._json(docker.call(["inspect", *ids]))
    _require({row["Id"]} == set(ids))
    return row, network


def _check_container(plan, row, network, image_id, *, ready):
    identity = store._validate_identity(
        {"container": row["Id"], "image": image_id, "network": network["Id"]}
    )
    store._verify(
        plan,
        [row],
        network,
        set(),
        identity,
        running=row["State"]["Running"],
        ready=ready,
    )
    return identity


def _begin(root, docker, fd, plan, image_ids, pin, revision):
    identity = store._verify_seal(root, fd, plan)
    row, network = _inspect(docker, plan["name"], identity["network"])
    _require(row is not None and row["Id"] == identity["container"])
    _require(identity["image"] == image_ids[pin])
    running = row["State"]["Running"]
    _check_container(plan, row, network, image_ids[pin], ready=running)
    if not running:
        _clean_shutdown(row)
    return {
        "schema_version": 1,
        "project": plan["name"],
        "source_revision": revision,
        "from": pin,
        "original": identity,
        "images": image_ids,
        "data": _data_identity(fd),
    }


def _resume(fd, plan, image_ids, revision):
    intent = image_build._record(fd, store.TRANSITION_PENDING)
    _require(
        intent["schema_version"] == 1
        and intent["from"] in PINS
        and intent["project"] == plan["name"]
        and intent["source_revision"] == revision
        and intent["images"] == image_ids
        and intent["data"] == _data_identity(fd)
    )
    store._validate_identity(intent["original"])
    _require(intent["original"]["image"] == image_ids[intent["from"]])
    return intent


def _clean_shutdown(row):
    state = row["State"]
    _require(
        state["Status"] == "exited"
        and state["Running"] is False
        and state["ExitCode"] == 0
        and state["OOMKilled"] is False
    )


def _stop(docker, fd, plans, intent, row):
    original = row["Id"] == intent["original"]["container"]
    healthy = row["State"].get("Health", {}).get("Status") == "healthy"
    project, network_id = intent["project"], intent["original"]["network"]
    if row["State"]["Running"]:
        docker.call(["stop", "--time", "60", row["Id"]], timeout=70)
    stopped, network = _inspect(docker, project, network_id)
    _require(stopped is not None and stopped["Id"] == row["Id"])
    pin = row["Config"]["Image"]
    _check_container(
        plans[pin], stopped, network, intent["images"][pin], ready=False
    )
    _require(stopped["State"]["Running"] is False)
    if original or healthy:
        _clean_shutdown(stopped)
    # A candidate that failed its initial replay had no clients. Its failure
    # must still leave the journal intact before another image can try it.
    store._verify_aof(fd)
    docker.call(["rm", row["Id"]])


def _complete(root, fd, docker, plans, intent, target):
    project = intent["project"]
    network_id = intent["original"]["network"]
    images = intent["images"]
    row, network = _inspect(docker, project, network_id)
    if row is not None:
        pin = row["Config"]["Image"]
        _check_container(plans[pin], row, network, images[pin], ready=False)
        if pin != target:
            _stop(docker, fd, plans, intent, row)
            row = None
    if row is None or not row["State"]["Running"]:
        store._verify_aof(fd)
    plan = plans[target]
    private_io.write_file(
        fd,
        "compose.json",
        store._assets(plan)["compose.json"],
        replace=True,
        max_bytes=store.MAX_RECORD_BYTES,
    )
    store._start(docker, root, pull_missing=False)
    row, network = _inspect(docker, project, network_id)
    _require(row is not None)
    identity = _check_container(plan, row, network, images[target], ready=True)
    _write(fd, "identity.json", identity)
    receipt = {**intent, "to": target, "identity": identity}
    _write(fd, store.TRANSITION_RECEIPT, receipt)
    os.unlink(store.TRANSITION_PENDING, dir_fd=fd)
    os.fsync(fd)
    return receipt


def _transition(root, fd, docker, project, target, revision):
    plans = {pin: store._config(root, project, image=pin) for pin in PINS}
    image_ids = {pin: docker.inspect(pin)["Id"] for pin in PINS}
    raw = private_io.read_file(
        fd, "compose.json", mode=0o600, max_bytes=store.MAX_RECORD_BYTES
    )
    (pin,) = [
        pin for pin, plan in plans.items() if private_io.canonical(plan) == raw
    ]
    store._verify_assets(root, fd, plans[pin])
    if store.TRANSITION_PENDING in os.listdir(fd):
        intent = _resume(fd, plans[pin], image_ids, revision)
    elif pin == target:
        return _already_completed(root, fd, docker, plans[pin], image_ids[pin])
    else:
        intent = _begin(root, docker, fd, plans[pin], image_ids, pin, revision)
        _write(fd, store.TRANSITION_PENDING, intent)
    return _complete(root, fd, docker, plans, intent, target)


def _already_completed(root, fd, docker, plan, image_id):
    identity = store._verify_seal(root, fd, plan)
    receipt = image_build._record(fd, store.TRANSITION_RECEIPT)
    row, network = _inspect(docker, plan["name"], identity["network"])
    _require(row is not None)
    _require(
        _check_container(plan, row, network, image_id, ready=True) == identity
    )
    return receipt


def transition(state, docker, *, project, direction, revision):
    """Transition exactly one recorded singleton with no attached clients."""
    try:
        with ExitStack() as stack:
            stack.enter_context(store._project_lock(docker, project))
            fd = private_io.open_child_directory(state.fd, store.DIRECTORY)
            stack.callback(os.close, fd)
            return _transition(
                state.root / store.DIRECTORY,
                fd,
                docker,
                project,
                TARGETS[direction],
                revision,
            )
    except (OSError, ValueError, KeyError, TypeError):
        raise SessionTransitionError("session_transition_unverified") from None


def run(config, direction, *, repo_root):
    """Hold the product lock through the session-store transition receipt."""
    revision = require_clean_revision(repo_root)
    with (
        locked_state(config, inspect_models=False) as state,
        ExitStack() as stack,
    ):
        names = unmanaged_state_names(state)
        _require(
            not names
            & {
                "active.json",
                bindings.ROUTED,
                bindings.STANDBY,
                bindings.JOURNAL,
                CATALOG_RETIREMENT,
            }
        )
        _require(not started_receipts(state))
        docker = restart._client(stack, None, time.monotonic() + 300, 128)
        receipt = transition(
            state,
            docker,
            project=config.session_project,
            direction=direction,
            revision=revision,
        )
    return {
        "schema_version": 1,
        "status": "session_store_transitioned",
        "from": receipt["from"],
        "to": receipt["to"],
        "active_changed": False,
    }
