"""Record each scheduled refresh for the host heartbeat to check.

The refresh and the heartbeat run under different accounts. The record holds
only a status, times, fixed texts, days left on the client credential and
counts with public dataset IDs, so every local account may read it.
Its directory belongs to the refresh account, and only that can write there.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from depositarai import private_io
from depositarai.ckan_ids import CKAN_UUID
from depositarai.operations import refresh_policy
from depositarai.serialization import canonical_json, strict_json

STATUS_FILE = Path("/var/lib/depositarai-refresh-status/last-run.json")
SUCCEEDED = {"refreshed", "unchanged"}
# These nights keep yesterday's catalog, and the next run catches up.
QUIET = {"deferred", "skipped"}
# A scheduled start that hits one of these did no work that night.
NEVER_STARTED = {"outside_start_window", "product_operation_busy"}
ATTEMPT = "scheduled.lock"
# A run ends at most 78 minutes after its start, so two records in a row are
# at most 25 h 18 min apart. A stopped timer or a killed run leaves a gap.
RUN_LIMIT = timedelta(hours=26)
# One quiet night puts two successes at most 49 h 18 min apart. A second
# quiet night in a row passes this limit.
SUCCESS_LIMIT = timedelta(hours=50)
# Stands in for a success time that the record does not have.
NEVER = "1970-01-01T00:00:00+00:00"
EXPIRING = "refresh_certificate_expiring"
UNAVAILABLE = "refresh_certificate_unavailable"
TOKEN = "refresh_token_expiry_unknown"
TOKEN_EXPIRING = "refresh_token_expiring"
TOKEN_MODE = "refresh_token_unsafe_mode"
# The downloadable file failed. The search can still serve the catalog.
DOWNLOAD_FAILED = "refresh_catalog_file_failed"
_INVALID = (OSError, ValueError, TypeError, KeyError, RecursionError)


class Progress:
    """Where the refresh is, and what its result says besides the outcome."""

    def __init__(self):
        self._stage, self._since = "config", time.monotonic()
        self.candidate_scale_down_error: str | None = None
        self._attempt: str | None = None
        self.idle_api = "skipped"
        self.capacity: dict | None = None
        self.oversized_record_ids: list | None = None
        self.refused_record_ids: list | None = None
        self.files: dict | None = None
        self.lost_entries: dict | None = None
        self.seconds: dict[str, int] = {}

    @property
    def attempt(self):
        return self._attempt

    def start(self, fd: int):
        self._attempt = uuid4().hex
        private_io.write_file(
            fd, ATTEMPT, self._attempt.encode(), replace=True, max_bytes=32
        )
        return self._attempt

    @property
    def stage(self):
        return self._stage

    @stage.setter
    def stage(self, stage: str):
        """Begin a stage, and add up the seconds of the one before."""
        now = time.monotonic()
        if spent := round(now - self._since):
            self.seconds[self._stage] = (
                self.seconds.get(self._stage, 0) + spent
            )
        self._stage, self._since = stage, now

    def details(self):
        # Otherwise the last stage would have no seconds.
        self.stage = self._stage
        return {
            name: value
            for name, value in vars(self).items()
            if value and not name.startswith("_")
        }


def running(fd: int, *, shared: bool = False):
    """Only a scheduled refresh holds this lock, inside the directory lock."""
    return private_io.lock_file(
        fd,
        ATTEMPT,
        shared=shared,
        create=False,
        busy=BlockingIOError(),
        unsafe=ValueError(),
        changed=ValueError(),
    )


def _refusal():
    """Read the last refused start, if there was one.

    A damaged record doesn't say its day. It counts until a refresh has
    written its result after it.
    """
    path = STATUS_FILE.with_name("last-refusal.json")
    try:
        refused = strict_json(path.read_bytes())
        ended = datetime.fromisoformat(refused["ended_at"])
        if not (ended.tzinfo and refused["status"]):
            raise ValueError
    except FileNotFoundError:
        return {}
    except _INVALID:
        if path.stat().st_mtime_ns < STATUS_FILE.stat().st_mtime_ns:
            return {}
        raise
    return refused


def _read():
    # A refused start never replaces an attempt, even if it writes last.
    refused = _refusal()
    try:
        result = strict_json(STATUS_FILE.read_bytes())
    except FileNotFoundError:
        if refused:
            return refused
        raise
    if refused and refused["ended_at"][:10] > result["ended_at"][:10]:
        return refused
    return result


def _previous():
    try:
        previous = _read()
    except _INVALID:
        return {}
    return previous if isinstance(previous, dict) else {}


def _last_success(previous: Mapping[str, Any]):
    """Keep only a real time, because every local account can read it."""
    try:
        return datetime.fromisoformat(previous["last_success_at"]).isoformat()
    except _INVALID:
        return None


def _credential(report: Mapping[str, Any]):
    """Copy only known codes and whole days across the account boundary."""
    value = report["kubeconfig"]
    if isinstance(value, dict):
        code = value.get("code")
        if code == TOKEN_MODE:
            return {"code": TOKEN_MODE}
        # A token without a known expiry raises a warning, not an outage.
        if code in (TOKEN, "refresh_token_no_expiry"):
            return {"code": TOKEN}
        days = value.get("days_left")
        if (
            code in ("ok", EXPIRING, TOKEN_EXPIRING)
            and type(days) is int
            and days >= 0
        ):
            return {"code": code, "days_left": days}
    return {"code": UNAVAILABLE}


def _file_streak(record: Mapping[str, Any]):
    """Accept only known stops and a consistent range of scheduled nights."""
    try:
        reason = record.get("reason")
        if record["status"] not in SUCCEEDED:
            return {}
        if (
            not isinstance(reason, str)
            or reason not in refresh_policy.FILE_REASONS
        ):
            return {}
        ended = datetime.fromisoformat(record["ended_at"])
        since = datetime.fromisoformat(
            record.get("files_since", record["ended_at"])
        )
        nights = (ended.date() - since.date()).days + 1
        if not since.tzinfo or not ended.tzinfo or since > ended:
            return {}
        if nights != record.get("files_nights", 1):
            return {}
        return {
            "reason": reason,
            "files_since": since.isoformat(),
            "files_nights": nights,
        }
    except _INVALID:
        return {}


def _record_files(status: dict[str, Any], previous: Mapping[str, Any]):
    if not _file_streak(status):
        return
    status.update(files_since=status["ended_at"], files_nights=1)
    if streak := _file_streak(previous):
        last_day = datetime.fromisoformat(previous["ended_at"]).date()
        today = datetime.fromisoformat(status["ended_at"]).date()
        if today == last_day + timedelta(days=1):
            status.update(
                files_since=streak["files_since"],
                files_nights=streak["files_nights"] + 1,
            )


def _lost_entries(result: Mapping[str, Any]):
    """Only fixed names, counts and three public IDs may cross accounts."""
    fields = (
        "licence",
        "notes",
        "formats",
        "time",
        "place",
        "process",
        "tags",
        "publisher",
        "language",
        "data_type",
    )
    losses = result.get("lost_entries")
    if not isinstance(losses, dict):
        return {}
    safe = {}
    for field in fields:
        row = losses.get(field)
        if not isinstance(row, dict):
            continue
        count, shared, ids = (
            row.get("count"),
            row.get("shared"),
            row.get("examples"),
        )
        if (
            type(count) is int
            and type(shared) is int
            and refresh_policy.warn_of_loss(count, shared)
            and isinstance(ids, list)
            and len(ids) == 3
            and all(
                isinstance(key, str) and CKAN_UUID.fullmatch(key)
                for key in ids
            )
        ):
            safe[field] = {"count": count, "shared": shared, "examples": ids}
    return {"lost_entries": safe} if safe else {}


def _diagnosis(result: Mapping[str, Any]):
    """Use the same allowlist across both sides of the public record."""
    outcome = result["status"]
    reason = result.get("reason")
    if outcome == "failed":
        allowed = refresh_policy.FAILURE_REASONS
    elif outcome == "paused":
        allowed = refresh_policy.PAUSE_REASONS
    elif outcome in SUCCEEDED:
        allowed = refresh_policy.FILE_REASONS
    else:
        allowed = {
            "prepare_deadline",
            "scheduler_capacity",
            "promotion_window_missed",
            "already_started",
        }
    if not isinstance(reason, str) or reason not in allowed:
        return {}
    details: dict[str, Any] = {"reason": reason}
    if reason == "refresh_space":
        details.update(refresh_policy.space_details(result))
    if reason == "k3s_refresh_file_limit_invalid":
        field = result.get("file_limit")
        if (
            isinstance(field, str)
            and field in refresh_policy.FILE_LIMIT_MINIMUMS
        ):
            details["file_limit"] = field
    return details


def _public_outcome(result: Mapping[str, Any]):
    outcome = result["status"]
    if outcome in ("blocked", "scheduler_capacity_unavailable"):
        return {**result, "status": "failed", "reason": outcome}
    if outcome not in SUCCEEDED | QUIET | {"paused"}:
        return {**result, "status": "failed"}
    return result


def _publish(result: Mapping[str, Any], attempt: str | None):
    now = datetime.now(timezone.utc).isoformat()
    previous = _previous()
    recorded_today = str(previous.get("ended_at"))[:10] == now[:10]
    if result.get("reason") == "already_started" and recorded_today:
        # Keep the outcome of the run that did tonight's work.
        return
    success = _last_success(previous)
    result = _public_outcome(result)
    if result["status"] == "failed":
        result = {**result, "reason": refresh_policy.failure_reason(result)}
    if result["status"] in SUCCEEDED:
        success = now
    status = {
        "status": result["status"],
        "ended_at": now,
        "last_success_at": success,
    }
    if attempt:
        status["attempt"] = attempt
    details = _diagnosis(result)
    status.update(details)
    status.update(_lost_entries(result))
    status.update(refresh_policy.next_step(status))
    if "kubeconfig" in result:
        status["kubeconfig"] = _credential(result)
    _record_files(status, previous)
    # Two starts can overlap, so each writes its own temporary file.
    path = STATUS_FILE
    if (
        result.get("reason") in NEVER_STARTED
        or result.get("reason") == "already_started"
    ):
        path = path.with_name("last-refusal.json")
    _publish_file(path, canonical_json(status))


def _publish_file(path: Path, data: bytes):
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_bytes(data)
    temporary.chmod(0o644)
    temporary.replace(path)


def record(result: Mapping[str, Any], *, attempt: str | None = None):
    """Publish a scheduled result and return it with its final status.

    A failed write leaves the refresh result alone. The missing or old record
    then raises the alert.
    """
    if result.get("reason") in NEVER_STARTED:
        result = {**result, "status": "failed"}
    try:
        _publish(result, attempt)
    except OSError as error:
        detail = type(error).__name__
        print(f"k3s_refresh_status_write_failed {detail}", file=sys.stderr)
    return result


def record_download(*, failed: bool):
    """Keep the first failure across hourly retries and nightly records."""
    marker = STATUS_FILE.with_name("download-failed")
    try:
        if not STATUS_FILE.exists():
            return
        if not failed:
            marker.unlink(missing_ok=True)
        elif not marker.exists():
            now = datetime.now(timezone.utc).isoformat()
            _publish_file(marker, now.encode("ascii"))
    except OSError as error:
        detail = type(error).__name__
        print(f"k3s_refresh_status_write_failed {detail}", file=sys.stderr)


def _download_failure():
    try:
        marker = STATUS_FILE.with_name("download-failed")
        since = datetime.fromisoformat(marker.read_text(encoding="ascii"))
        if since.tzinfo is None:
            raise ValueError(DOWNLOAD_FAILED)
        return since.isoformat()
    except FileNotFoundError:
        pass
    return None


def _unfinished(journal: Mapping[str, Any], result: Mapping[str, Any]):
    # Older journals only recorded the day. A duplicate start can write
    # "already_started" after a cut, but it didn't finish that attempt.
    day = journal.get("scheduled_day", journal.get("day"))
    if not day or day != journal.get("day"):
        return None
    started = date.fromisoformat(day)
    finished = None
    if ended := result.get("ended_at"):
        finished = (
            datetime.fromisoformat(ended).astimezone(timezone.utc).date()
        )
        if finished > started:
            return None
    if attempt := journal.get("scheduled_attempt"):
        if result.get("attempt") == attempt:
            return None
    elif finished == started and result.get("reason") != "already_started":
        return None
    return {
        "status": "interrupted",
        "started_on": started.isoformat(),
        "last_success_at": _last_success(result),
    }


def last_refresh(journal: Mapping[str, Any] | None = None):
    """Read the last scheduled result without copying free text into output."""
    record = _previous()
    try:
        if journal and (unfinished := _unfinished(journal, record)):
            return unfinished
        if record["status"] in ("blocked", "scheduler_capacity_unavailable"):
            record = _public_outcome(record)
        outcome = record["status"]
        if outcome not in SUCCEEDED | QUIET | {"failed", "paused"}:
            return None
        ended = datetime.fromisoformat(record["ended_at"])
        if ended.tzinfo is None:
            return None
        result: dict[str, Any] = {
            "status": outcome,
            "ended_at": ended.isoformat(),
            "last_success_at": _last_success(record),
        }
        if outcome in ("paused", "failed"):
            result.update(_diagnosis(record))
        if "kubeconfig" in record:
            result["kubeconfig"] = _credential(record)
        result.update(_file_streak(record))
        result.update(_lost_entries(record))
        if since := _download_failure():
            result["download_failed_since"] = since
    except _INVALID:
        return None
    return result


def check():
    """Return ``ok``, or a fixed code when the refresh needs attention."""
    now = datetime.now(timezone.utc)
    try:
        status = _read()
        ended = datetime.fromisoformat(status["ended_at"])
        success = datetime.fromisoformat(
            status.get("last_success_at") or NEVER
        )
        if not success <= ended <= now:
            return "refresh_unavailable"
        if status["status"] not in SUCCEEDED | QUIET:
            if status.get("reason") == "refresh_space":
                return "refresh_space"
            return "refresh_failed"
        if now - ended > RUN_LIMIT:
            return "refresh_overdue"
        if now - success > SUCCESS_LIMIT:
            return "refresh_stale"
        if _download_failure():
            return DOWNLOAD_FAILED
        streak = _file_streak(status)
        if streak.get("files_nights", 0) >= 3:
            return streak["reason"]
    except _INVALID:
        return "refresh_unavailable"
    return "ok"


def check_certificate():
    """Report the last client check independently of the night's outcome."""
    try:
        status = _read()
        ended = datetime.fromisoformat(status["ended_at"])
        age = datetime.now(timezone.utc) - ended
        if not timedelta() <= age <= RUN_LIMIT:
            return UNAVAILABLE
        code = _credential(status)["code"]
    except _INVALID:
        return UNAVAILABLE
    return code
