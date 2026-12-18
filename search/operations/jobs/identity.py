"""Read job receipts and verify job, task and source identities."""

import os
import re
import shlex
from pathlib import Path
from typing import Literal, overload

from search.operations.shared import private_io
from search.operations.shared.digests import canonical_json_sha256
from search.serialization import strict_json

from .pueue import ENVIRONMENT, command, require

SHA256 = re.compile(r"[0-9a-f]{64}\Z")
REVISION = re.compile(r"[0-9a-f]{40}\Z")
JOB_ID = re.compile(r"[0-9a-f]{32}\Z")
MAX_RECORD = 64 * 1024
TERMINAL = frozenset({"completed", "partial", "checkpoint", "cancelled"})


def digest(value):
    return canonical_json_sha256(value)


def path(value):
    require(
        type(value) is str
        and value.isascii()
        and all(ord(character) >= 32 for character in value),
        "path_invalid",
    )
    result = Path(value)
    require(
        result.is_absolute() and result.resolve() == result, "path_invalid"
    )
    return result


@overload
def read(
    filename, *, raw: Literal[True], maximum: int = MAX_RECORD
) -> bytes: ...


@overload
def read(
    filename, *, raw: bool = False, maximum: int = MAX_RECORD
) -> object: ...


def read(filename, *, raw: bool = False, maximum: int = MAX_RECORD) -> object:
    """Read raw bytes or decode an untrusted JSON value."""
    filename = path(str(filename))
    fd = private_io.open_directory(filename.parent)
    try:
        encoded = private_io.read_file(
            fd, filename.name, mode=0o600, max_bytes=maximum
        )
        private_io.verify_directory(fd, filename.parent)
        return encoded if raw else strict_json(encoded)
    finally:
        os.close(fd)


def common_directory(source):
    result = command(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            source,
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        ]
    )
    require(result.returncode == 0, "source_invalid")
    return path(result.stdout.decode("ascii").strip())


def launcher(registry, identifier):
    return [
        "/usr/bin/python3",
        "-I",
        "-S",
        "-B",
        str(Path(registry["operator_source"]) / "scripts/search_jobs.py"),
        "execute",
        "--job",
        identifier,
    ]


def task(registry, identifier, state, task_id):
    value = state["tasks"].get(str(task_id))
    require(
        type(value) is dict
        and value.get("label") == "depositarai-" + identifier
        and value.get("command") == shlex.join(launcher(registry, identifier))
        and value.get("path") == registry["root"],
        "task_identity_changed",
    )
    require(
        value.get("envs")
        in (
            ENVIRONMENT,
            {**ENVIRONMENT, "PUEUE_GROUP": "heavy", "PUEUE_WORKER_ID": "0"},
        ),
        "task_environment_changed",
    )
    return next(iter(value["status"]))
