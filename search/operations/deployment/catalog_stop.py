"""Stop one catalog slot that no record uses; keep its data and records.

Every catalog data-recipe change makes ``stage-catalog`` open a new slot
under ``catalogs/``. Once the routed release uses the new slot and the old
release has stopped, the old slot's containers still run.

``session`` refuses before the operation receipt, changing nothing, while
a switch or another operation is open, while any record may still use the
slot, or unless the host holds exactly the slot's recorded runtime. A
record uses the slot when it names its Compose project or its directory.

``run`` stops the containers and seals ``stopped.json`` before removing
any of them. A retry uses that record to finish removal of the recorded
containers and bridge, including slots stopped by older checkouts. The
catalog index volume, data and receipts remain available for inspection.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import os
import re
import subprocess

from search.operations.catalog import execution, policy
from search.operations.catalog.backend import MAX_SLOTS
from search.operations.config import ProductConfig
from search.operations.deployment import runtime_docker, teardown
from search.operations.deployment.gateway import bindings
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import controller as release
from search.operations.shared import private_io
from search.operations.state import StateStore, started_receipts

PARENT = "catalogs"
SLOT = re.compile(r"[0-9a-f]{12}-[0-9a-f]{12}\Z")
PREFIX = "depositar-ai-catalog-"
STOPPED = "stopped.json"
STOP_SECONDS = 30
# Reverse start order: the embedding service shares Fess's network
# namespace, and Fess needs OpenSearch.
ORDER = ("ollama-embedding", "fess-search", "opensearch-search")
# State-root records that may name the slot, and the code each refuses with.
ROOT_RECORDS = (
    ("release-candidate.json", "release_referenced"),
    ("index-candidate.json", "candidate"),
    ("query-candidate.json", "candidate"),
)
BINDING_RECORDS = ("intent.json", "prepared.json", "compose.json")
# The staged metadata a slot was prepared from.
BUNDLE_FIELDS = ("bundle_path", "manifest_sha256", "document_count")
_LOCAL_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
    OverflowError,
    subprocess.SubprocessError,
)

# Closed codes the CLI may report; a test keeps this equal to every code
# this module raises.
ERROR_CODES = frozenset(
    "catalog_stop_" + code
    for code in (
        "busy",
        "candidate",
        "clients_attached",
        "container_state_ambiguous",
        "failed",
        "operation_started",
        "product_state_invalid",
        "records_invalid",
        "release_referenced",
        "routed",
        "runtime_changed",
        "runtime_unrecorded",
        "switch_open",
        "unknown",
    )
)


class CatalogStopError(ValueError):
    """A stop precondition failed; ``args[0]`` is a closed code."""


def _require(condition, code):
    if not condition:
        raise CatalogStopError("catalog_stop_" + code)


@contextmanager
def _closed(code="failed"):
    """Pass closed codes; report any other local or Docker error as
    ``code``.
    """
    try:
        yield
    except CatalogStopError:
        raise
    except _LOCAL_ERRORS:
        raise CatalogStopError("catalog_stop_" + code) from None


@dataclass(frozen=True)
class Slot:
    """One catalog slot's sealed plan and completed runtime record."""

    name: str
    plan: dict
    runtime: dict

    @property
    def project(self):
        return PREFIX + self.name

    @property
    def network(self):
        return self.project + "_search_backend"

    @property
    def markers(self):
        """Strings that name the slot: its project and its directory."""
        return (self.project, "/" + PARENT + "/" + self.name + "/")

    def record(self):
        """The ``stopped.json`` that a stop of this slot writes."""
        return {
            "schema_version": 1,
            "status": "catalog_stopped",
            "project": self.project,
            "runtime_sha256": hashlib.sha256(
                private_io.canonical(self.runtime)
            ).hexdigest(),
            "container_ids": self.runtime["container_ids"],
            "network_id": self.runtime["network_id"],
        }


def _open(stack, parent_fd, name):
    descriptor = private_io.open_child_directory(parent_fd, name)
    stack.callback(os.close, descriptor)
    return descriptor


def _names(value, markers):
    """Whether any key or string inside a JSON value names the slot."""
    pending = [value]
    while pending:
        item = pending.pop()
        if type(item) is str:
            if any(marker in item + "/" for marker in markers):
                return True
        elif type(item) is dict:
            pending += [*item, *item.values()]
        elif type(item) is list:
            pending += item
    return False


def _valid(slot):
    plan, runtime = slot.plan, slot.runtime
    if type(plan) is not dict or type(runtime) is not dict:
        return False
    roles, images = runtime.get("container_ids"), runtime.get("image_ids")
    return (
        plan.get("project") == runtime.get("project") == slot.project
        and runtime.get("status") == "running"
        and type(runtime.get("network_id")) is str
        and policy.CONTAINER_ID.fullmatch(runtime["network_id"]) is not None
        and type(roles) is dict
        and type(images) is dict
        and set(roles) == set(images) == policy.SERVICES
        and len(set(roles.values())) == len(roles)
        and all(
            type(value) is str and policy.CONTAINER_ID.fullmatch(value)
            for value in roles.values()
        )
    )


def _read_slot(stack, store, name):
    """Open the slot and read its plan and completed runtime record."""
    _require(type(name) is str and SLOT.fullmatch(name) is not None, "unknown")
    _require(PARENT in os.listdir(store.fd), "unknown")
    parent = _open(stack, store.fd, PARENT)
    _require(name in os.listdir(parent), "unknown")
    work = _open(stack, parent, name)
    _require("runtime.json" in os.listdir(work), "runtime_unrecorded")
    with _closed("records_invalid"):
        slot = Slot(
            name,
            image_build._record(work, "plan.json"),
            image_build._record(work, "runtime.json"),
        )
        _require(_valid(slot), "records_invalid")
        if STOPPED in os.listdir(work):
            _require(
                image_build._record(work, STOPPED) == slot.record(),
                "records_invalid",
            )
    return slot, work


def _admit(config, store):
    _require(
        isinstance(config, ProductConfig)
        and isinstance(store, StateStore)
        and store.root == config.state_root
        and os.geteuid() != 0,
        "product_state_invalid",
    )
    _require(bindings.JOURNAL not in os.listdir(store.fd), "switch_open")
    _require(not started_receipts(store), "operation_started")


# Records ------------------------------------------------------------------


def _binding_records(stack, store, names):
    """The active pointer and both gateway bindings' records."""
    values = [store.read("active.json")] if "active.json" in names else []
    for binding in (bindings.ROUTED, bindings.STANDBY):
        if binding in names:
            descriptor = _open(stack, store.fd, binding)
            present = set(os.listdir(descriptor))
            values += [
                image_build._record(descriptor, record)
                for record in BINDING_RECORDS
                if record in present
            ]
    return values


def _releases(stack, store, names, slot):
    """Every release slot, and those whose records name the catalog slot."""
    if "releases" not in names:
        return set(), set()
    parent = _open(stack, store.fd, "releases")
    found, using = set(os.listdir(parent)), set()
    for name in sorted(found):
        _require(release.SLOT.fullmatch(name) is not None, "records_invalid")
        with ExitStack() as entry:
            descriptor = _open(entry, parent, name)
            records = set(os.listdir(descriptor))
            _require(records <= release.FILES, "records_invalid")
            if any(
                _names(image_build._record(descriptor, record), slot.markers)
                for record in sorted(records)
            ):
                using.add(name)
    return found, using


def _routed(values, found):
    """The release slots that the pointer and the bindings name."""
    _require(all(type(value) is dict for value in values), "records_invalid")
    projects = {value.get("release_project") for value in values} - {None}
    routed = set()
    for project in projects:
        _require(
            type(project) is str and project.startswith("depositar-ai-"),
            "records_invalid",
        )
        routed.add(project.removeprefix("depositar-ai-"))
    # A routed release whose records are gone cannot show its catalog.
    _require(routed <= found, "records_invalid")
    return routed


def _candidate_uses(store, names, slot):
    """Whether the staged metadata may still select this slot.

    ``candidate.json`` names a bundle, not a slot. Once ``prepare-index``
    binds it in ``index-candidate.json``, that slot alone is the
    candidate's; until then any slot of the same bundle may be selected.
    """
    if "candidate.json" not in names:
        return False
    candidate = store.read("candidate.json")

    def same(plan):
        return type(plan) is dict and all(
            plan.get(key) == candidate[key] for key in BUNDLE_FIELDS
        )

    return same(slot.plan) and not (
        "index-candidate.json" in names
        and same(store.read("index-candidate.json"))
    )


def _require_unused(store, slot):
    """Refuse when any record that a command reads may use the slot."""
    names = set(os.listdir(store.fd))
    with ExitStack() as stack:
        values = _binding_records(stack, store, names)
        found, using = _releases(stack, store, names, slot)
    _require(
        not any(_names(value, slot.markers) for value in values), "routed"
    )
    _require(not (using & _routed(values, found)), "routed")
    _require(not using, "release_referenced")
    for record, code in ROOT_RECORDS:
        _require(
            record not in names
            or not _names(store.read(record), slot.markers),
            code,
        )
    _require(not _candidate_uses(store, names, slot), "candidate")


# Docker -------------------------------------------------------------------


def _container(row, slot):
    """Whether one recorded container runs; refuse any other identity."""
    labels = (row.get("Config") or {}).get("Labels") or {}
    role = labels.get("com.docker.compose.service")
    _require(
        role in policy.SERVICES
        and row.get("Id") == slot.runtime["container_ids"][role]
        and row.get("Image") == slot.runtime["image_ids"][role]
        and labels.get("com.docker.compose.project") == slot.project
        and labels.get("com.docker.compose.oneoff") == "False",
        "runtime_changed",
    )
    state = row.get("State")
    _require(
        type(state) is dict
        and state.get("Paused") is False
        and state.get("Restarting") is False
        and state.get("Dead") is False,
        "container_state_ambiguous",
    )
    if state.get("Running") is True:
        return True
    _require(
        state.get("Running") is False
        and state.get("Status") in {"exited", "created"},
        "container_state_ambiguous",
    )
    return False


def _network(docker, slot):
    """The slot's network, with no member but the slot's own services."""
    rows = image_build._json(docker.call(["network", "inspect", slot.network]))
    _require(
        type(rows) is list and len(rows) == 1 and type(rows[0]) is dict,
        "runtime_changed",
    )
    row = rows[0]
    _require(
        row.get("Name") == slot.network
        and row.get("Id") == slot.runtime["network_id"]
        and (row.get("Labels") or {}).get("com.docker.compose.project")
        == slot.project,
        "runtime_changed",
    )
    # A release API or another client still attached means the slot is used.
    _require(
        set(row.get("Containers") or {})
        <= set(slot.runtime["container_ids"].values()),
        "clients_attached",
    )
    return row


def _observe(docker, slot, *, stopped):
    """Verify exact runtime ownership, or the remaining subset after stop."""
    try:
        ids, networks = runtime_docker.project_inventory(docker, slot.project)
    except runtime_docker.InferenceError as error:
        if str(error) in {
            "inference_container_inventory_invalid",
            "inference_network_inventory_invalid",
        }:
            raise CatalogStopError("catalog_stop_runtime_changed") from None
        raise
    recorded = set(slot.runtime["container_ids"].values())
    _require(
        set(ids) <= recorded and networks <= {slot.network}, "runtime_changed"
    )
    if not stopped:
        _require(
            set(ids) == recorded and networks == {slot.network},
            "runtime_changed",
        )
    if networks:
        _network(docker, slot)
    rows = image_build._json(docker.call(["inspect", *ids])) if ids else []
    _require(
        type(rows) is list
        and len(rows) == len(ids)
        and all(type(row) is dict for row in rows)
        and {row.get("Id") for row in rows} == set(ids),
        "runtime_changed",
    )
    running = {row["Id"]: _container(row, slot) for row in rows}
    if stopped:
        _require(not any(running.values()), "runtime_changed")
    return running, bool(networks)


def _lock(stack, config, slot):
    """Hold the slot's catalog operation lock without waiting."""
    data = config.state_root / PARENT / slot.name / "data"
    try:
        stack.enter_context(execution.operation_lock({"data": data}))
    except BlockingIOError:
        raise CatalogStopError("catalog_stop_busy") from None


# Session ------------------------------------------------------------------


class _Stop:
    """The stop that ``session`` checked, run under the operation receipt."""

    def __init__(self, path, slot, work, docker, running):
        self.path, self.slot, self.work = path, slot, work
        self.docker, self.running = docker, running

    def _stop(self):
        """Stop every service before sealing the authorization for removal."""
        roles = self.slot.runtime["container_ids"]
        stopped = []
        for role in ORDER:
            identifier = roles[role]
            if self.running.get(identifier):
                self.docker.call(
                    ["stop", "--time", str(STOP_SECONDS), identifier],
                    timeout=STOP_SECONDS + 30,
                )
                stopped.append(identifier)
        done = STOPPED in os.listdir(self.work)
        running, network = _observe(self.docker, self.slot, stopped=done)
        _require(not any(running.values()), "runtime_changed")
        private_io.verify_directory(self.work, self.path)
        if not done:
            private_io.write_json(
                self.work,
                STOPPED,
                self.slot.record(),
                max_bytes=image_build.MAX_RECORD_BYTES,
            )
        return stopped, running, network

    def _remove(self, remaining, network):
        """Remove only the stopped container IDs and recorded empty bridge."""
        roles = self.slot.runtime["container_ids"]
        removed = []
        for role in ORDER:
            identifier = roles[role]
            if identifier in remaining:
                self.docker.call(["rm", identifier], timeout=60)
                removed.append(identifier)
        network_id = None
        if network:
            row = _network(self.docker, self.slot)
            _require(not row.get("Containers"), "clients_attached")
            network_id = self.slot.runtime["network_id"]
            self.docker.call(["network", "rm", network_id])
        _require(
            runtime_docker.project_inventory(self.docker, self.slot.project)
            == ([], set()),
            "runtime_changed",
        )
        return {"container_ids": removed, "network_id": network_id}

    def run(self):
        """Stop and remove the unused runtime while preserving its evidence."""
        with _closed():
            stopped, remaining, network = self._stop()
            removed = self._remove(remaining, network)
        return {
            "schema_version": 1,
            "status": "catalog_stopped",
            "catalog": self.slot.name,
            "project": self.slot.project,
            "stopped_container_ids": stopped,
            "removed": removed,
            "kept": {
                "record": PARENT + "/" + self.slot.name,
                "volume": self.slot.project + "-index",
            },
            "active_changed": False,
        }


@contextmanager
def session(config, store, name, *, docker_runner=None):
    """Check every refusal before the operation receipt; change nothing.

    The caller holds the product lock. The session holds the slot's
    catalog operation lock until the caller leaves.

    :param name: the slot's directory name under ``catalogs/``.
    :return: a context that yields the checked stop.
    """
    with ExitStack() as stack:
        with _closed():
            _admit(config, store)
            slot, work = _read_slot(stack, store, name)
            with _closed("records_invalid"):
                _require_unused(store, slot)
            _lock(stack, config, slot)
            docker = stack.enter_context(teardown._Docker(docker_runner))
            running, _ = _observe(
                docker, slot, stopped=STOPPED in os.listdir(work)
            )
        path = config.state_root / PARENT / slot.name
        yield _Stop(path, slot, work, docker, running)


def summary(store):
    """List the catalog slots against the limit and name stopped ones.

    Local records only, never Docker. ``slots`` and ``stopped`` are None
    when ``catalogs/`` cannot be read safely.
    """
    try:
        if PARENT not in os.listdir(store.fd):
            return {"slots": [], "stopped": [], "limit": MAX_SLOTS}
        with ExitStack() as stack:
            parent = _open(stack, store.fd, PARENT)
            names = sorted(os.listdir(parent))
            stopped = [
                name
                for name in names
                if SLOT.fullmatch(name)
                and STOPPED in os.listdir(_open(stack, parent, name))
            ]
    except (OSError, ValueError):
        return {"slots": None, "stopped": None, "limit": MAX_SLOTS}
    return {"slots": names, "stopped": stopped, "limit": MAX_SLOTS}
