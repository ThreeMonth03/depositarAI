"""Persist the public entry's selected mode across deployment generations."""

from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import os
import re
import shutil
import uuid

from search.operations.shared import persistent_usage, private_io
from search.serialization import strict_json


MODES = ("normal", "tightened", "maintenance")
SELECTIONS = (*MODES, "status", "previous")
STATE_DIRECTORY = "public-entry-mode"
ENABLED_MARKER = ".public-entry-modes-enabled"
# The native gateway rejects arbitrary mounts inside /run.
MOUNT = "/etc/depositar-public-entry-mode"
OPEN_FILE = MOUNT + "/current/open"
MAINTENANCE_CODE = "public_entry_maintenance"
MAINTENANCE_MARKER = b'data-public-entry-mode="maintenance"'
ERROR_CODES = frozenset(
    {
        "public_entry_mode_state_invalid",
        "public_entry_mode_state_unconfirmed",
        "public_entry_mode_restore_required",
        "public_entry_mode_no_previous",
        "public_entry_mode_capacity",
    }
)
CHANGE = re.compile(r"change-[0-9a-f]{32}")
PENDING_CHANGE = ".pending-change"
LEGACY_FIELDS = frozenset(
    {
        "schema_version",
        "change",
        "time",
        "mode",
        "previous_mode",
        "previous_change",
    }
)


class ModeError(ValueError):
    """Report a mode-state failure without including operator input."""


@contextmanager
def _directory(state_root):
    directory = private_io.open_directory(state_root / STATE_DIRECTORY)
    try:
        yield directory
    finally:
        os.close(directory)


def _validate_record(record, target):
    version = record["schema_version"]
    legacy = version == 1 and record.keys() == LEGACY_FIELDS
    current = (
        version == 2
        and record.keys() == LEGACY_FIELDS | {"operator_uid"}
        and type(record["operator_uid"]) is int
        and record["operator_uid"] >= 0
    )
    if not (legacy or current):
        raise ModeError("public_entry_mode_state_invalid")
    if (
        record["change"] != target
        or record["mode"] not in MODES
        or record["previous_mode"] not in (*MODES, None)
    ):
        raise ModeError("public_entry_mode_state_invalid")


def _read(directory):
    target = os.readlink("current", dir_fd=directory)
    if CHANGE.fullmatch(target) is None:
        raise ModeError("public_entry_mode_state_invalid")
    change = private_io.open_child_directory(directory, target)
    try:
        record = strict_json(
            private_io.read_file(
                change, "record.json", mode=0o600, max_bytes=2048
            )
        )
        _validate_record(record, target)
        mode = record["mode"]
        if mode != "maintenance":
            if private_io.read_file(
                change, "open", mode=0o600, max_bytes=16
            ) != mode.encode("ascii"):
                raise ModeError("public_entry_mode_state_invalid")
        elif "open" in os.listdir(change):
            raise ModeError("public_entry_mode_state_invalid")
        return record
    finally:
        os.close(change)


def _publish(directory, mode, prior):
    identifier = uuid.uuid4().hex
    target = "change-" + identifier
    record = {
        "schema_version": 2,
        "change": target,
        "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "mode": mode,
        "previous_mode": prior["mode"] if prior else None,
        "previous_change": prior["change"] if prior else None,
        "operator_uid": os.getuid(),
    }
    raw = private_io.canonical(record)
    _reclaim_unpublished(directory, prior)
    if not _history_has_room(directory, mode):
        if prior is None or prior["mode"] != "maintenance":
            raise ModeError("public_entry_mode_capacity")
        _compact_history(directory, prior)
    # Record the intended target before creating it. An interrupted switch
    # can then reclaim this directory without pruning published history.
    os.symlink(target, PENDING_CHANGE, dir_fd=directory)
    os.fsync(directory)
    change = private_io.open_child_directory(directory, target, create=True)
    try:
        private_io.write_file(change, "record.json", raw, max_bytes=2048)
        if mode != "maintenance":
            private_io.write_file(
                change, "open", mode.encode("ascii"), max_bytes=16
            )
    finally:
        os.close(change)
    _publish_selector(directory, target, prior)
    with suppress(OSError):
        os.unlink(PENDING_CHANGE, dir_fd=directory)
    return record


def _history_has_room(directory, mode):
    used = persistent_usage.directory_bytes(directory, allocated=True)
    reserve = persistent_usage.publication_bytes(directory, 2048, 16)
    # One record remains available to reopen the entrance after maintenance.
    if mode == "maintenance":
        reserve += persistent_usage.publication_bytes(directory, 2048)
    return used + reserve <= persistent_usage.MODE_HISTORY_BYTES


def _protected_changes(prior):
    return (prior["change"], prior["previous_change"]) if prior else ()


def _remove_change(directory, name):
    with suppress(FileNotFoundError):
        shutil.rmtree(name, dir_fd=directory)


def _reclaim_unpublished(directory, prior):
    try:
        target = os.readlink(PENDING_CHANGE, dir_fd=directory)
    except FileNotFoundError:
        return
    if CHANGE.fullmatch(target) is None:
        raise ModeError("public_entry_mode_state_invalid")
    # Persist the selector observed after any unconfirmed switch before
    # removing its unpublished candidate.
    os.fsync(directory)
    if target not in _protected_changes(prior):
        _remove_change(directory, target)
    os.unlink(PENDING_CHANGE, dir_fd=directory)
    os.fsync(directory)


def _compact_history(directory, prior):
    # Legacy installations may enter maintenance above the current budget.
    # Keep both published records used by the selector and previous mode.
    protected = _protected_changes(prior)
    for name in os.listdir(directory):
        if CHANGE.fullmatch(name) and name not in protected:
            _remove_change(directory, name)
    os.fsync(directory)


def _publish_selector(directory, target, prior):
    # Edge and gateway follow one atomic selector on their read-only mounts.
    _replace_selector(directory, target)
    try:
        os.fsync(directory)
    except OSError:
        if prior is not None:
            try:
                _replace_selector(directory, prior["change"])
                os.fsync(directory)
            except OSError:
                raise ModeError(
                    "public_entry_mode_state_unconfirmed"
                ) from None
        raise


def _replace_selector(directory, target):
    temporary = ".current-" + uuid.uuid4().hex
    os.symlink(target, temporary, dir_fd=directory)
    try:
        os.replace(
            temporary, "current", src_dir_fd=directory, dst_dir_fd=directory
        )
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)


def initialize(state_root, *, existing=False):
    """Initialize only the first mode-enabled preparation."""
    root = private_io.open_directory(state_root)
    try:
        names = os.listdir(root)
        if STATE_DIRECTORY not in names:
            if existing or ENABLED_MARKER in names:
                raise ModeError("public_entry_mode_restore_required")
            abandoned = (
                name for name in names if name.startswith(".entry-mode-")
            )
            used = persistent_usage.directory_bytes(
                root, abandoned, allocated=True
            )
            reserve = persistent_usage.publication_bytes(root, 2048, 16)
            if used + reserve > persistent_usage.MODE_HISTORY_BYTES:
                raise ModeError("public_entry_mode_capacity")
            staging = ".entry-mode-" + uuid.uuid4().hex
            directory = private_io.open_child_directory(
                root, staging, create=True
            )
            try:
                _publish(directory, "normal", None)
            finally:
                os.close(directory)
            os.rename(
                staging, STATE_DIRECTORY, src_dir_fd=root, dst_dir_fd=root
            )
            os.fsync(root)
        current_mode(state_root)
        if ENABLED_MARKER not in names:
            private_io.write_file(root, ENABLED_MARKER, b"1\n", max_bytes=2)
    finally:
        os.close(root)


def _select(directory, selection):
    prior = _read(directory)
    if selection == "status":
        return prior, False
    if selection == "previous":
        selection = prior["previous_mode"]
        if selection is None:
            raise ModeError("public_entry_mode_no_previous")
    if selection == prior["mode"]:
        return prior, False
    return _publish(directory, selection, prior), True


def select(state_root, selection):
    """Read or change the selector under the public-entry operation lock."""
    if selection not in SELECTIONS:
        raise ModeError("public_entry_mode_state_invalid")
    try:
        with _directory(state_root) as directory:
            return _select(directory, selection)
    except ModeError:
        raise
    except FileNotFoundError:
        raise ModeError("public_entry_mode_restore_required") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise ModeError("public_entry_mode_state_invalid") from None


def current_mode(state_root):
    return select(state_root, "status")[0]["mode"]


def upgrade_status(state_root):
    """Check the selector and report whether reopening will compact history."""
    if not any(
        os.path.lexists(state_root / name)
        for name in (STATE_DIRECTORY, ENABLED_MARKER)
    ):
        return {"mode": None, "compaction_on_exit": False}
    record, _ = select(state_root, "status")
    with _directory(state_root) as directory:
        return {
            "mode": record["mode"],
            "compaction_on_exit": (
                record["mode"] == "maintenance"
                and not _history_has_room(directory, "normal")
            ),
        }
