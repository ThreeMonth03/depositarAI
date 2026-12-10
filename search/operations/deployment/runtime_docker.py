"""Bounded local Docker client shared by verified private runtime workflows.

Callers own command and runtime-authority policy. The client retains fixed
operator diagnostics, an isolated CLI environment and per-workflow budgets.
The default command runner and image JSON parsing remain owned by image_build.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import time

from search.operations.deployment.images import build as image_build
from search.operations.shared.bounded_process import (
    MAX_INPUT_BYTES,
    valid_input,
)


MAX_COMMANDS = 64
TOTAL_SECONDS = 1800
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")
VOLUME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_PROJECT_INVENTORY_FORMAT = (
    '{"Id":{{json .ID}},'
    '"Project":{{json (.Label "com.docker.compose.project")}}}'
)
_NETWORK_INVENTORY_FORMAT = '{"Name":{{json .Name}}}'


class InferenceError(ValueError):
    """Fixed operator errors without command output, Env, secrets or bytes."""


class UnverifiedBindSource(ValueError):
    """Docker reported a bind source that cannot be resolved on this host."""


def _stdin_options(input_bytes, max_input_bytes):
    if not valid_input(input_bytes, max_input_bytes):
        raise InferenceError("inference_input_invalid")
    if input_bytes is None:
        return {}
    options = {"input_bytes": input_bytes}
    if max_input_bytes != MAX_INPUT_BYTES:
        options["max_input_bytes"] = max_input_bytes
    return options


class Docker:
    """Reuse shared bounded pipe capture, with this workflow's closed
    budget.
    """

    def __init__(
        self,
        client,
        runner,
        *,
        deadline=None,
        max_commands=MAX_COMMANDS,
        verify_client=None,
    ):
        if type(max_commands) is not int or not 1 <= max_commands <= 128:
            raise InferenceError("inference_command_budget_invalid")
        self.max_commands = max_commands
        if verify_client is not None and not callable(verify_client):
            raise InferenceError("inference_client_guard_invalid")
        self.verify_client = verify_client
        self.prefix = [
            "docker",
            "--host",
            image_build.DOCKER_HOST,
            "--config",
            str(client),
        ]
        self.environment = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }
        self.runner = image_build._run if runner is None else runner
        self.deadline = (
            time.monotonic() + TOTAL_SECONDS if deadline is None else deadline
        )
        self.calls, self.total_bytes = 0, 0

    def call(
        self,
        arguments,
        *,
        timeout=30,
        input_bytes=None,
        max_input_bytes=MAX_INPUT_BYTES,
    ):
        stdin = _stdin_options(input_bytes, max_input_bytes)
        if self.verify_client is not None:
            self.verify_client()
        self.calls += 1
        remaining = self.deadline - time.monotonic()
        if self.calls > self.max_commands or remaining <= 0:
            raise InferenceError("inference_command_budget")
        try:
            result = self.runner(
                self.prefix + arguments,
                timeout=min(timeout, remaining),
                environment=dict(self.environment),
                **stdin,
            )
            if self.verify_client is not None:
                self.verify_client()
            return self._checked_stdout(result)
        except InferenceError:
            raise
        except subprocess.TimeoutExpired:
            raise InferenceError("inference_command_timeout") from None
        except image_build.ImageBuildError as error:
            if str(error) == "image_build_command_timeout":
                raise InferenceError("inference_command_timeout") from None
            raise InferenceError("inference_command_failed") from None
        except (OSError, ValueError, subprocess.SubprocessError, UnicodeError):
            raise InferenceError("inference_command_failed") from None

    def _checked_stdout(self, result):
        streams = [
            value.encode("utf-8") if type(value) is str else value
            for value in (result.stdout, result.stderr)
        ]
        if (
            any(type(value) is not bytes for value in streams)
            or type(result.returncode) is not int
        ):
            raise InferenceError("inference_command_invalid")
        size = sum(map(len, streams))
        self.total_bytes += size
        if (
            size > image_build.MAX_OUTPUT_BYTES
            or self.total_bytes > image_build.MAX_TOTAL_OUTPUT_BYTES
        ):
            raise InferenceError("inference_output_limit")
        if time.monotonic() > self.deadline:
            raise InferenceError("inference_command_timeout")
        if result.returncode != 0:
            raise InferenceError("inference_command_failed")
        return streams[0]

    def inspect(self, reference, *, platform=None):
        arguments = ["image", "inspect"]
        if platform is not None:
            if platform != "linux/amd64":
                raise InferenceError("inference_image_platform_invalid")
            arguments += ["--platform", platform]
        value = image_build._json(
            self.call([*arguments, "--format", "{{json .}}", reference])
        )
        if type(value) is not dict:
            raise InferenceError("inference_image_inspection_invalid")
        return value


def verified_bind_source(source):
    """Resolve an existing Docker bind source without assuming a suffix."""
    if not isinstance(source, str) or "\x00" in source:
        raise ValueError("docker_bind_source_invalid")
    path = Path(source)
    if path.anchor != "/" or ".." in path.parts:
        raise ValueError("docker_bind_source_invalid")
    try:
        return Path(os.path.realpath(path, strict=True))
    except (OSError, UnicodeError):
        raise UnverifiedBindSource() from None


def _container_ids(raw):
    try:
        ids = raw.decode("ascii").splitlines()
    except UnicodeError:
        raise InferenceError("inference_container_inventory_invalid") from None
    if len(set(ids)) != len(ids) or any(
        _CONTAINER_ID.fullmatch(value) is None for value in ids
    ):
        raise InferenceError("inference_container_inventory_invalid")
    return ids


def _mount_sources(rows):
    binds, volumes = set(), set()
    for row in rows:
        mounts = row["mounts"]
        if type(mounts) is not list:
            raise ValueError("docker_mount_inventory_invalid")
        for mount in mounts:
            kind = mount["Type"]
            if kind == "bind":
                binds.add(verified_bind_source(mount["Source"]))
            elif kind == "volume":
                name = mount.get("Name")
                if not isinstance(name, str) or not VOLUME_NAME.fullmatch(
                    name
                ):
                    raise ValueError("docker_mount_inventory_invalid")
                volumes.add(name)
            elif kind != "tmpfs" or mount["Source"] != "":
                raise ValueError("docker_mount_inventory_invalid")
    return binds, volumes


def mount_sources(docker):
    """Verify bind paths and volume names across all container states."""
    command = ["ps", "--all", "--no-trunc", "--quiet"]
    ids = _container_ids(docker.call(command))
    rows = []
    if ids:
        raw = docker.call(
            [
                "container",
                "inspect",
                "--format",
                '{"id":{{json .Id}},"mounts":{{json .Mounts}}}',
                *ids,
            ]
        )
        rows = [image_build._json(line) for line in raw.splitlines()]
    if len(rows) != len(ids) or {row["id"] for row in rows} != set(ids):
        raise ValueError("docker_mount_inventory_invalid")
    sources = _mount_sources(rows)
    if set(_container_ids(docker.call(command))) != set(ids):
        raise ValueError("docker_mount_inventory_invalid")
    return sources


def network_references(docker, row):
    """Read active endpoints and references from all container states."""
    # Docker matches either filter against stored network settings, even
    # when a container has no active endpoint or no assigned network ID.
    raw = docker.call(
        [
            "ps",
            "--all",
            "--quiet",
            "--no-trunc",
            "--filter",
            "network=" + row["Name"],
            "--filter",
            "network=" + row["Id"],
        ]
    )
    return set(_container_ids(raw)) | set(row.get("Containers") or {})


def project_inventory(docker, project, *, exact_network=None):
    """Read bounded container IDs and network names for one Compose project."""
    raw = docker.call(
        [
            "ps",
            "--all",
            "--quiet",
            "--no-trunc",
            "--filter",
            "label=com.docker.compose.project=" + project,
        ]
    )
    ids = _container_ids(raw)
    if len(ids) > 3:
        raise InferenceError("inference_container_inventory_invalid")
    raw = docker.call(
        [
            "network",
            "ls",
            "--no-trunc",
            "--format",
            "{{json .}}",
            "--filter",
            "name=" + (exact_network or project + "_"),
        ]
    )
    networks = [image_build._json(line) for line in raw.splitlines()]
    if any(type(value) is not dict for value in networks):
        raise InferenceError("inference_network_inventory_invalid")
    names = [value.get("Name") for value in networks]
    if exact_network is not None:
        names = [name for name in names if name == exact_network]
    if (
        len(names) > 2
        or any(type(name) is not str for name in names)
        or len(set(names)) != len(names)
    ):
        raise InferenceError("inference_network_inventory_invalid")
    return ids, set(names)


def _inventory_rows(docker, arguments, fields, code):
    raw = docker.call(arguments)
    try:
        rows = [image_build._json(line) for line in raw.splitlines()]
    except image_build.ImageBuildError:
        raise InferenceError(code) from None
    if any(type(row) is not dict or set(row) != fields for row in rows):
        raise InferenceError(code)
    return rows


def _inventory_projects(projects):
    if type(projects) not in {tuple, list} or not projects:
        raise InferenceError("inference_container_inventory_invalid")
    for name in projects:
        if (
            type(name) is not str
            or not 1 <= len(name) <= 128
            or not name.isascii()
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
        ):
            raise InferenceError("inference_container_inventory_invalid")
    if len(set(projects)) != len(projects):
        raise InferenceError("inference_container_inventory_invalid")
    return tuple(projects)


def _inventory_container(row):
    identifier, project = row["Id"], row["Project"]
    if (
        type(identifier) is not str
        or _CONTAINER_ID.fullmatch(identifier) is None
        or type(project) is not str
        or not project
    ):
        raise InferenceError("inference_container_inventory_invalid")
    return identifier, project


def _inventory_container_groups(rows, projects):
    groups = {name: [] for name in projects}
    seen = set()
    for row in rows:
        identifier, project = _inventory_container(row)
        if identifier in seen:
            raise InferenceError("inference_container_inventory_invalid")
        seen.add(identifier)
        if project in groups:
            groups[project].append(identifier)
    if any(len(values) > 3 for values in groups.values()):
        raise InferenceError("inference_container_inventory_invalid")
    return groups


def _inventory_network_groups(rows, projects, exact_networks):
    names = [row["Name"] for row in rows]
    if any(type(name) is not str or not name for name in names):
        raise InferenceError("inference_network_inventory_invalid")
    if len(set(names)) != len(names):
        raise InferenceError("inference_network_inventory_invalid")
    present = set(names)
    other = present - set(exact_networks.values())
    groups = {
        project: present & {exact_networks[project]}
        if project in exact_networks
        else {name for name in other if project + "_" in name}
        for project in projects
    }
    if any(len(values) > 2 for values in groups.values()):
        raise InferenceError("inference_network_inventory_invalid")
    return groups


def project_inventories(docker, projects, *, exact_networks=None):
    """Discover full project membership with two minimal metadata commands.

    Inspect callers receive only requested project IDs and network names.
    Network substring matching preserves the single-project CLI policy;
    unrelated container configuration and Env are never requested here.
    """
    projects = _inventory_projects(projects)
    containers = _inventory_rows(
        docker,
        [
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            "label=com.docker.compose.project",
            "--format",
            _PROJECT_INVENTORY_FORMAT,
        ],
        {"Id", "Project"},
        "inference_container_inventory_invalid",
    )
    ids = _inventory_container_groups(containers, projects)
    networks = _inventory_rows(
        docker,
        [
            "network",
            "ls",
            "--no-trunc",
            "--format",
            _NETWORK_INVENTORY_FORMAT,
        ],
        {"Name"},
        "inference_network_inventory_invalid",
    )
    names = _inventory_network_groups(networks, projects, exact_networks or {})
    return {project: (ids[project], names[project]) for project in projects}
