"""The scheduled refresh status record shared with the host heartbeat."""

import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

from search.operations.shared import private_io
from search.serialization import strict_json

PATH = Path("/var/lib/depositarai-refresh-status/last-run.json")
DIRECTORY_MODE = 0o2750
FILE_MODE = 0o640
MAX_BYTES = 2048
DAILY = timedelta(days=1)
# The latest admitted start is just before 19:32, with a 76-minute timeout.
RUN_ALLOWANCE = timedelta(minutes=78)
OUTCOME_CODES = {
    "failed": "refresh_failed",
    "late": "refresh_late",
    "lock_busy": "refresh_lock_busy",
}
ALERT_CODES = frozenset(OUTCOME_CODES.values()) | {
    "refresh_config",
    "refresh_unavailable",
    "refresh_stale",
    "refresh_timer",
}
_HEALTHY_OUTCOMES = {"refreshed", "unchanged", "deferred", "skipped"}
_FIELDS = {
    "outcome",
    "started_at",
    "ended_at",
    "revision",
    "next_elapse",
    "timer_state",
}


def daily_slot(now):
    return now.replace(hour=19, minute=30, second=0, microsecond=0)


def read_record(fd, name):
    directory = os.fstat(fd)
    if stat.S_IMODE(directory.st_mode) != DIRECTORY_MODE:
        raise ValueError("refresh_status_directory_mode")
    record = strict_json(
        private_io.read_file(
            fd,
            name,
            owner=directory.st_uid,
            mode=FILE_MODE,
            max_bytes=MAX_BYTES,
        )
    )
    if (
        type(record) is not dict
        or record.keys() - {"invocation_id"} != _FIELDS
    ):
        raise ValueError("refresh_status_fields")
    return record


def _read(path):
    fd = private_io.open_directory_path(path.parent)
    try:
        record = read_record(fd, path.name)
    finally:
        os.close(fd)
    revision = record["revision"]
    if not isinstance(revision, str) or not re.fullmatch(
        r"[0-9a-fA-F]{40}", revision
    ):
        raise ValueError("refresh_status_revision")
    return record


def _utc(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() != timedelta(0):
        raise ValueError("refresh_status_time_not_utc")
    return instant


def _timer_ok(record, ended, now):
    state = record["timer_state"]
    if state not in ("running", "waiting") or record["next_elapse"] is None:
        return False
    reported = _utc(record["next_elapse"])
    expected = daily_slot(ended)
    if expected <= ended:
        expected += DAILY
    # systemd re-arms a running timer only once its service has exited.
    if state == "running" and reported == expected - DAILY:
        reported += DAILY
    return reported == expected and now < expected + RUN_ALLOWANCE


def check(path, *, now=None):
    """Return a fixed host heartbeat code based on the last scheduled run."""
    if path is None:
        return "refresh_config"
    now = datetime.now(timezone.utc) if now is None else now
    try:
        record = _read(path)
        started, ended = _utc(record["started_at"]), _utc(record["ended_at"])
        outcome = record["outcome"]
        if not started <= ended <= now or (
            outcome not in OUTCOME_CODES and outcome not in _HEALTHY_OUTCOMES
        ):
            return "refresh_unavailable"
        if outcome in OUTCOME_CODES:
            return OUTCOME_CODES[outcome]
        if now - started > timedelta(hours=26):
            return "refresh_stale"
        return "ok" if _timer_ok(record, ended, now) else "refresh_timer"
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        OverflowError,
    ):
        return "refresh_unavailable"
