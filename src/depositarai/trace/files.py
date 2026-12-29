"""Open and remove only validated private trace-owned files."""

import os
import re
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.private_files import is_private_file
from depositarai.serialization import strict_json

from .contract import TraceManifest
from .limits import MAXIMA

SESSION_ID = re.compile(r"[0-9a-f]{32}")
EVENT_NAME = re.compile(r"turn-([0-9]{3})\.json")
MANIFEST = "manifest.json"
UNSEALED = ".unsealed.json"
LOCK = ".trace.lock"
MANIFEST_BYTES = 65536
_GAP_STATUSES = {
    "oversize",
    "queue_full",
    "session_limit",
    "total_limit",
    "unavailable",
    "incomplete",
    "shutdown",
    "projection_invalid",
}


def event_name(turn: int) -> str:
    return f"turn-{turn:03d}.json"


def valid_turn(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAXIMA["max_turns"]


def is_gap_status(value: object) -> bool:
    return value in _GAP_STATUSES


def session_id(value: Any):
    if type(value) is not str or SESSION_ID.fullmatch(value) is None:
        raise ValueError("trace_session_id_invalid")
    return value


def names(fd: int, maximum: int):
    result = []
    with os.scandir(fd) as entries:
        for entry in entries:
            if len(result) >= maximum:
                raise ValueError("trace_directory_limit")
            result.append(entry.name)
    return result


def regular(
    info: os.stat_result,
    maximum: int,
    *,
    links: int = 1,
    allow_empty: bool = False,
):
    if (
        not is_private_file(info, links=links)
        or not (0 if allow_empty else 1) <= info.st_size <= maximum
    ):
        raise ValueError("trace_file_unsafe")


def sessions(root: int):
    found = names(root, MAXIMA["max_sessions"] + 1)
    return [name for name in found if name != LOCK]


@contextmanager
def locked_root(path: str | Path, *, verify_names: bool = True):
    with (
        private_io.opened_directory(Path(path), create=True) as root,
        private_io.lock_file(
            root,
            LOCK,
            busy=BlockingIOError("trace_lock_busy"),
            unsafe=ValueError("trace_lock_unsafe"),
            changed=ValueError("trace_lock_changed"),
        ),
    ):
        private_io.verify_directory(root, path)
        if verify_names:
            for name in sessions(root):
                session_id(name)
        yield root
        private_io.verify_directory(root, path)


@contextmanager
def child(root: int, identifier: str, *, create: bool = False):
    fd = private_io.open_child_directory(
        root, session_id(identifier), create=create
    )
    try:
        yield fd
    finally:
        os.close(fd)


def read_manifest(
    fd: int, identifier: str, maximum: int = MAXIMA["max_turns"]
):
    raw = private_io.read_file(
        fd, MANIFEST, mode=0o600, max_bytes=MANIFEST_BYTES
    )
    value = TraceManifest.model_validate(strict_json(raw)).model_dump()
    if (
        value["shared_search_id"] != identifier
        or not 0 <= value["created_at"] < value["expires_at"] < 1e12
    ):
        raise ValueError("trace_manifest_invalid")
    _turns(value["turns"], maximum)
    _gaps(value["gaps"])
    return value


def complete(
    manifest: Mapping[str, Any], events: list[dict[str, Any]]
) -> bool:
    """Require the same nonempty, uninterrupted evidence at seal and export."""
    actual = [event["turn"] for event in events]
    return (
        bool(actual)
        and actual == manifest["turns"]
        and actual == list(range(1, len(actual) + 1))
        and not manifest["gaps"]
        and all(event["capture"]["complete"] for event in events)
    )


def _turns(value: list[int], maximum: int):
    if (
        type(value) is not list
        or len(value) > maximum
        or any(not valid_turn(turn) for turn in value)
        or value != sorted(set(value))
    ):
        raise ValueError("trace_manifest_turns_invalid")


def _gaps(value: Sequence[Mapping[str, Any]]):
    if type(value) is not list or len(value) > MAXIMA["max_turns"]:
        raise ValueError("trace_manifest_gaps_invalid")
    for gap in value:
        if (
            type(gap) is not dict
            or set(gap) != {"turn", "status"}
            or not valid_turn(gap["turn"])
            or not is_gap_status(gap["status"])
        ):
            raise ValueError("trace_manifest_gap_invalid")


def _record_bytes(name: str, event_bytes: int):
    if name in {MANIFEST, UNSEALED}:
        return MANIFEST_BYTES
    match = EVENT_NAME.fullmatch(name)
    if match is not None and valid_turn(int(match[1])):
        return event_bytes
    raise ValueError("trace_directory_unowned")


def _staging_alias(
    staged: os.stat_result,
    records: Mapping[str, os.stat_result],
    event_bytes: int,
):
    aliases = [
        name
        for name, info in records.items()
        if private_io.identity(info) == private_io.identity(staged)
    ]
    if len(aliases) > 1:
        raise ValueError("trace_file_unsafe")
    regular(
        staged,
        max(event_bytes, MANIFEST_BYTES),
        links=1 + len(aliases),
        allow_empty=not aliases,
    )
    return next(iter(aliases), None)


def _verify_file(fd: int, name: str, expected: os.stat_result):
    actual = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if private_io.identity(actual) != private_io.identity(expected):
        raise ValueError("trace_file_changed")


def _discard_staging(
    fd: int,
    name: str,
    expected: os.stat_result,
    records: dict[str, os.stat_result],
    alias: str | None,
    event_bytes: int,
):
    _verify_file(fd, name, expected)
    if alias is not None:
        _verify_file(fd, alias, expected)
    os.unlink(name, dir_fd=fd)
    os.fsync(fd)
    if alias is not None:
        linked = os.stat(alias, dir_fd=fd, follow_symlinks=False)
        if (
            private_io.directory_identity(linked)
            != private_io.directory_identity(expected)
            or linked.st_size != expected.st_size
            or linked.st_mtime_ns != expected.st_mtime_ns
        ):
            raise ValueError("trace_file_changed")
        regular(linked, _record_bytes(alias, event_bytes))
        records[alias] = linked


def recover_and_inventory(
    fd: int,
    maximum: int = MAXIMA["max_turns"],
    event_bytes: int = MAXIMA["max_event_bytes"],
):
    """Recover one interrupted publication while holding the writer lock.

    Accounting and removal must recognize everything an earlier writer
    could admit, even after the operator lowers the capture limits.
    """
    entries = names(fd, maximum + 3)
    staged = [
        name for name in entries if private_io.RECORD_TEMP.fullmatch(name)
    ]
    if len(staged) > 1 or len(entries) - len(staged) > maximum + 2:
        raise ValueError("trace_directory_limit")
    records = {
        name: os.stat(name, dir_fd=fd, follow_symlinks=False)
        for name in entries
        if name not in staged
    }
    alias = stage = None
    if staged:
        stage = os.stat(staged[0], dir_fd=fd, follow_symlinks=False)
        alias = _staging_alias(stage, records, event_bytes)
    for name, info in records.items():
        regular(
            info,
            _record_bytes(name, event_bytes),
            links=2 if name == alias else 1,
            allow_empty=True,
        )
    if stage is not None:
        _discard_staging(fd, staged[0], stage, records, alias, event_bytes)
    return records


def remove_session(
    root: int,
    identifier: str,
    files: Mapping[str, os.stat_result],
    expected_directory: tuple[int, ...],
):
    """Remove inode-pinned files, retaining the expiry record until last."""
    with child(root, identifier) as fd:
        if private_io.directory_identity(os.fstat(fd)) != expected_directory:
            raise ValueError("trace_directory_changed")
        for name, expected in files.items():
            _verify_file(fd, name, expected)
        for name in sorted(files, key=lambda entry: entry == MANIFEST):
            expected = files[name]
            _verify_file(fd, name, expected)
            os.unlink(name, dir_fd=fd)
        os.fsync(fd)
        named = os.stat(identifier, dir_fd=root, follow_symlinks=False)
        if private_io.directory_identity(named) != expected_directory:
            raise ValueError("trace_directory_changed")
        os.rmdir(identifier, dir_fd=root)
        os.fsync(root)
