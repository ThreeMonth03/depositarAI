"""Open and remove only validated private trace-owned files."""

import fcntl
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path

from search.operations.shared import private_io
from search.serialization import strict_json

SESSION_ID = re.compile(r"[0-9a-f]{32}")
EVENT_NAME = re.compile(r"turn-([0-9]{3})\.json")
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


def valid_gap_turn(value: object) -> bool:
    return type(value) is int and 1 <= value <= 100


def is_gap_status(value: object) -> bool:
    return value in _GAP_STATUSES


def session_id(value):
    if type(value) is not str or SESSION_ID.fullmatch(value) is None:
        raise ValueError("trace_session_id_invalid")
    return value


def names(fd, maximum):
    result = []
    with os.scandir(fd) as entries:
        for entry in entries:
            if len(result) >= maximum:
                raise ValueError("trace_directory_limit")
            result.append(entry.name)
    return result


def regular(info, maximum, *, links=1, allow_empty=False):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != links
        or stat.S_IMODE(info.st_mode) != 0o600
        or not (0 if allow_empty else 1) <= info.st_size <= maximum
    ):
        raise ValueError("trace_file_unsafe")


@contextmanager
def locked_root(path, maximum, *, verify_names=True):
    root = private_io.open_directory(Path(path), create=True)
    lock = None
    try:
        lock = os.open(
            ".trace.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=root,
        )
        info = os.fstat(lock)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("trace_lock_unsafe")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        private_io.verify_directory(root, path)
        if verify_names:
            for name in names(root, maximum + 1):
                if name != ".trace.lock":
                    session_id(name)
        yield root
        private_io.verify_directory(root, path)
    finally:
        if lock is not None:
            os.close(lock)
        os.close(root)


@contextmanager
def child(root, identifier, *, create=False):
    fd = private_io.open_child_directory(
        root, session_id(identifier), create=create
    )
    try:
        yield fd
    finally:
        os.close(fd)


def read_manifest(fd, identifier, maximum):
    raw = private_io.read_file(
        fd, "manifest.json", mode=0o600, max_bytes=MANIFEST_BYTES
    )
    value = strict_json(raw)
    required = {
        "trace_version",
        "test_session_id",
        "created_at",
        "expires_at",
        "turns",
        "gaps",
        "sealed",
        "writer_id",
    }
    if type(value) is not dict or set(value) != required:
        raise ValueError("trace_manifest_invalid")
    if (
        type(value["trace_version"]) is not int
        or value["trace_version"] != 1
        or type(value["writer_id"]) is not str
        or SESSION_ID.fullmatch(value["writer_id"]) is None
        or type(value["sealed"]) is not bool
        or value["test_session_id"] != identifier
        or type(value["created_at"]) not in {int, float}
        or type(value["expires_at"]) not in {int, float}
        or not 0 <= value["created_at"] < value["expires_at"] < 1e12
    ):
        raise ValueError("trace_manifest_invalid")
    _turns(value["turns"], maximum)
    _gaps(value["gaps"])
    return value


def _turns(value, maximum):
    if (
        type(value) is not list
        or len(value) > maximum
        or any(type(turn) is not int or not 1 <= turn <= 100 for turn in value)
        or value != sorted(set(value))
    ):
        raise ValueError("trace_manifest_turns_invalid")


def _gaps(value):
    if type(value) is not list or len(value) > 100:
        raise ValueError("trace_manifest_gaps_invalid")
    for gap in value:
        if (
            type(gap) is not dict
            or set(gap) != {"turn", "status"}
            or not valid_gap_turn(gap["turn"])
            or not is_gap_status(gap["status"])
        ):
            raise ValueError("trace_manifest_gap_invalid")


def _record_bytes(name, event_bytes):
    if name in {"manifest.json", ".unsealed.json"}:
        return MANIFEST_BYTES
    match = EVENT_NAME.fullmatch(name)
    if match is not None and 1 <= int(match[1]) <= 100:
        return event_bytes
    raise ValueError("trace_directory_unowned")


def _staging_alias(staged, records, event_bytes):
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


def _discard_staging(fd, name, expected, records, alias, event_bytes):
    actual = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if private_io.identity(actual) != private_io.identity(expected):
        raise ValueError("trace_file_changed")
    if alias is not None:
        linked = os.stat(alias, dir_fd=fd, follow_symlinks=False)
        if private_io.identity(linked) != private_io.identity(expected):
            raise ValueError("trace_file_changed")
    os.unlink(name, dir_fd=fd)
    os.fsync(fd)
    if alias is not None:
        linked = os.stat(alias, dir_fd=fd, follow_symlinks=False)
        if (
            _directory_identity(linked) != _directory_identity(expected)
            or linked.st_size != expected.st_size
            or linked.st_mtime_ns != expected.st_mtime_ns
        ):
            raise ValueError("trace_file_changed")
        regular(linked, _record_bytes(alias, event_bytes))
        records[alias] = linked


def inventory(fd, maximum, event_bytes):
    """Recover one interrupted publication while holding the writer lock."""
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
    alias = None
    if staged:
        stage = os.stat(staged[0], dir_fd=fd, follow_symlinks=False)
        alias = _staging_alias(stage, records, event_bytes)
    for name, info in records.items():
        regular(
            info,
            _record_bytes(name, event_bytes),
            links=2 if name == alias else 1,
        )
    if staged:
        _discard_staging(fd, staged[0], stage, records, alias, event_bytes)
    return records


def remove_session(root, identifier, files, expected_directory):
    """Remove inode-pinned files, retaining the expiry record until last."""
    with child(root, identifier) as fd:
        if _directory_identity(os.fstat(fd)) != expected_directory:
            raise ValueError("trace_directory_changed")
        for name, expected in files.items():
            actual = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if private_io.identity(actual) != private_io.identity(expected):
                raise ValueError("trace_file_changed")
        for name in sorted(files, key=lambda entry: entry == "manifest.json"):
            expected = files[name]
            actual = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if private_io.identity(actual) != private_io.identity(expected):
                raise ValueError("trace_file_changed")
            os.unlink(name, dir_fd=fd)
        os.fsync(fd)
        named = os.stat(identifier, dir_fd=root, follow_symlinks=False)
        if _directory_identity(named) != expected_directory:
            raise ValueError("trace_directory_changed")
        os.rmdir(identifier, dir_fd=root)
        os.fsync(root)


def _directory_identity(info):
    return info.st_dev, info.st_ino, info.st_uid, info.st_mode
