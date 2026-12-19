"""The Docker side of a runtime recovery: inspect, start and wait.

``inspect`` is read-only. It requires the host to hold exactly the recorded
layers: every recorded container under its own Compose project, service
and image; no other container in those projects; no other product project
with a container that is not stopped; every recorded network with its
recorded ID and only recorded members; and each container either running
with no crash restart or cleanly stopped. A container that shares another
one's network namespace must have started after it.

``start`` starts only recorded containers that are stopped, one wave at a
time in dependency order, and waits until every container of the wave
reports healthy. It never creates, removes, recreates or restarts a
container, and never uses Compose.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from search.operations.deployment import process_identity, runtime_docker
from search.operations.deployment.images import build as image_build

PREFIX = "depositar-ai-"
POLL_SECONDS = 10
HEALTH_POLLS = 90
START_SECONDS = 3 * HEALTH_POLLS * POLL_SECONDS
# The catalog's Fess needs a healthy OpenSearch; Ollama joins Fess's
# network namespace. Other layers start all their containers at once.
WAVES = {
    "catalog": (
        ("opensearch-search",),
        ("fess-search",),
        ("ollama-embedding",),
    )
}
_INVENTORY_FORMAT = (
    '{"Id":{{json .ID}},'
    '"Project":{{json (.Label "com.docker.compose.project")}},'
    '"State":{{json .State}}}'
)
_NETWORK_FORMAT = '{"Name":{{json .Name}}}'
_STOPPED = frozenset({"exited", "created"})

ERROR_CODES = frozenset(
    "runtime_recovery_" + code
    for code in (
        "container_changed",
        "container_crashed",
        "container_missing",
        "container_state_ambiguous",
        "container_unhealthy",
        "container_unknown",
        "health_timeout",
        "image_changed",
        "namespace_stale",
        "network_changed",
        "peer_unknown",
        "project_unknown",
        "runtime_changed",
    )
)


class HostError(ValueError):
    """A closed ``runtime_recovery_*`` code; never Docker output."""


def _require(condition, code):
    if not condition:
        raise HostError("runtime_recovery_" + code)


@dataclass(frozen=True)
class Layer:
    """One recorded Compose project.

    :param roles: Compose service to recorded container ID.
    :param images: Compose service to recorded image ID.
    """

    name: str
    project: str
    roles: dict
    images: dict

    def waves(self):
        if self.name == "catalog" and "fess-search" in self.roles:
            return WAVES["catalog"]
        return (tuple(sorted(self.roles)),)


def _inventory(docker, layers):
    """Recorded projects hold only recorded containers.

    :return: the other product projects, which hold only stopped
        containers.
    """
    rows = runtime_docker._inventory_rows(
        docker,
        [
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            "label=com.docker.compose.project",
            "--format",
            _INVENTORY_FORMAT,
        ],
        {"Id", "Project", "State"},
        "inference_container_inventory_invalid",
    )
    expected = {layer.project: set(layer.roles.values()) for layer in layers}
    found, others = {project: set() for project in expected}, set()
    for row in rows:
        identifier, project = runtime_docker._inventory_container(row)
        if project in expected:
            _require(identifier in expected[project], "container_unknown")
            found[project].add(identifier)
        elif project.startswith(PREFIX):
            _require(row["State"] in _STOPPED, "project_unknown")
            others.add(project)
    _require(found == expected, "container_missing")
    return sorted(others)


def _rows(docker, identifiers):
    rows = image_build._json(docker.call(["inspect", *identifiers]))
    _require(
        type(rows) is list
        and all(type(row) is dict for row in rows)
        and sorted(row.get("Id") for row in rows) == sorted(identifiers),
        "runtime_changed",
    )
    return {row["Id"]: row for row in rows}


def _running(row):
    """Whether a recorded container runs; refuse any other state."""
    state = row.get("State")
    _require(type(state) is dict, "container_state_ambiguous")
    steady = (
        state.get("Paused") is False
        and state.get("Restarting") is False
        and state.get("Dead") is False
    )
    if steady and state.get("Running") is True:
        # A crash restart under the restart policy is never adopted.
        _require(row.get("RestartCount") == 0, "container_crashed")
        return True
    _require(
        steady
        and state.get("Running") is False
        and state.get("Status") == "exited",
        "container_state_ambiguous",
    )
    return False


def _container(row, layer, role, networks):
    labels = (row.get("Config") or {}).get("Labels") or {}
    _require(
        labels.get("com.docker.compose.project") == layer.project
        and labels.get("com.docker.compose.service") == role
        and labels.get("com.docker.compose.oneoff") == "False",
        "container_changed",
    )
    _require(row.get("Image") == layer.images[role], "image_changed")
    attached = (row.get("NetworkSettings") or {}).get("Networks") or {}
    _require(set(attached) <= set(networks), "network_changed")
    return _running(row)


def _started(value):
    """Docker's RFC 3339 start time, with up to nanosecond digits."""
    seconds, _dot, fraction = value.removesuffix("Z").partition(".")
    _require(
        value.endswith("Z") and (fraction.isdigit() or not fraction),
        "container_state_ambiguous",
    )
    return datetime.fromisoformat(seconds), int(fraction.ljust(9, "0"))


def _namespaces(layer, rows, running):
    """A joined network namespace must be the owner's current one."""
    for identifier in layer.roles.values():
        mode = (rows[identifier].get("HostConfig") or {}).get("NetworkMode")
        if type(mode) is not str or not mode.startswith("container:"):
            continue
        owner = mode.removeprefix("container:")
        _require(owner in layer.roles.values(), "container_changed")
        if running[identifier]:
            _require(
                running[owner]
                and _started(rows[identifier]["State"]["StartedAt"])
                >= _started(rows[owner]["State"]["StartedAt"]),
                "namespace_stale",
            )


def _networks(docker, networks, members):
    rows = runtime_docker._inventory_rows(
        docker,
        ["network", "ls", "--no-trunc", "--format", _NETWORK_FORMAT],
        {"Name"},
        "inference_network_inventory_invalid",
    )
    _require(set(networks) <= {row["Name"] for row in rows}, "network_changed")
    found = image_build._json(
        docker.call(["network", "inspect", *sorted(networks)])
    )
    if type(found) is not list:
        raise HostError("runtime_recovery_network_changed")
    rows = []
    for row in found:
        if type(row) is not dict:
            raise HostError("runtime_recovery_network_changed")
        rows.append(row)
    _require(
        {row.get("Name"): row.get("Id") for row in rows} == networks,
        "network_changed",
    )
    for row in rows:
        _require(set(row.get("Containers") or {}) <= members, "peer_unknown")


def inspect(docker, layers, networks):
    """Refuse unless the host holds exactly the recorded runtime.

    :param layers: the recorded layers in start order.
    :param networks: every recorded network name with its ID.
    :return: ``(running, others)``: container ID to whether it runs, and
        other product projects with only stopped containers.
    """
    others = _inventory(docker, layers)
    members = {
        identifier for layer in layers for identifier in layer.roles.values()
    }
    rows = _rows(docker, sorted(members))
    running = {}
    for layer in layers:
        for role, identifier in layer.roles.items():
            running[identifier] = _container(
                rows[identifier], layer, role, networks
            )
    for layer in layers:
        _namespaces(layer, rows, running)
    _networks(docker, networks, members)
    return running, others


def _healthy(row):
    """Whether a started container is healthy yet; refuse a failure."""
    state = row.get("State") or {}
    _require(row.get("RestartCount") == 0, "container_crashed")
    status = (state.get("Health") or {}).get("Status")
    _require(
        state.get("Running") is True
        and state.get("Restarting") is False
        and state.get("Paused") is False
        and status in {"starting", "healthy"},
        "container_unhealthy",
    )
    return status == "healthy"


def wait_healthy(docker, identifiers, sleep):
    """Wait for already-started containers to pass their health checks."""
    for attempt in range(HEALTH_POLLS):
        if attempt:
            sleep(POLL_SECONDS)
        rows = _rows(docker, identifiers)
        if all(_healthy(row) for row in rows.values()):
            return
    _require(False, "health_timeout")


def start(docker, layers, running, sleep):
    """Start stopped recorded containers in order and wait for health.

    :return: the IDs started, in start order.
    """
    started = []
    for layer in layers:
        for wave in layer.waves():
            identifiers = [layer.roles[role] for role in wave]
            stopped = [item for item in identifiers if not running[item]]
            if stopped:
                docker.call(["start", *stopped], timeout=120)
                started += stopped
            wait_healthy(docker, identifiers, sleep)
    return started


def successors(docker, sealed):
    """Map each recorded set of containers to the start it sealed.

    :param sealed: ``(layer, container_ids, start_identity_sha256)`` per
        recorded runtime proof.
    :return: one entry for each proof whose containers now run other
        processes than those it sealed.
    """
    rows = _rows(
        docker,
        sorted({item for _, ids, _ in sealed for item in ids.values()}),
    )
    entries = []
    for layer, ids, value in sealed:
        by_role = {role: rows[identifier] for role, identifier in ids.items()}
        for row in by_role.values():
            _healthy(row)
        observed = process_identity.observed_sha256(by_role)
        if observed != value:
            entries.append(
                {
                    "layer": layer,
                    "container_ids": dict(ids),
                    "observed_sha256": observed,
                    "sealed_sha256": value,
                }
            )
    return entries
