"""Evaluate cron snapshots and publish sanitized frontend alert transitions."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
import logging
import os
from pathlib import Path
import re
import stat
from time import monotonic, sleep
from typing import Optional
from uuid import uuid4

from search.operations.shared import private_io
from search.serialization import strict_json
from search.transport.version import CONVERSATION_CONTRACT_VERSION


_LOG = logging.getLogger(__name__)
_STATE_FILES = ("alert-state.json", "alert-state-backup.json")
_RUN_FILE = "last-run.json"
_OUTPUT_FILE = "last-check.json"
_SEQUENCE_FILE = ".run-sequence"
_JSON_RECORD_LIMIT = 4096
_STATE_LIMIT = 64 * 1024
_OUTPUT_LIMIT = 128 * 1024
_SCHEMA_VERSION = 1
_RECEIPT_VERSION = 1
# Retained checker receipts use this success-report schema.
_CHECK_SCHEMA_VERSION = 3
_MAX_HOMEPAGE_ASSETS = 8
_UNKNOWN = "unknown"
_REVISION = re.compile(r"[0-9a-f]{40}")
_EVENT_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_RUN_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_UTC = re.compile(r"[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z")
_RETRY_DELAYS = (0.05, 0.05)
_RETRYABLE = frozenset({"digest_mismatch", "heartbeat_missing"})
_REVISION_FIELDS = ("frontend_revision", "api_revision")
_FAULTS = frozenset(
    {
        "heartbeat_missing",
        "heartbeat_invalid",
        "digest_mismatch",
        "stale",
        "checker_failed",
        "checker_output_invalid",
    }
)
_RUN_RESULTS = frozenset({"ok", "checker_failed", "checker_output_invalid"})
_SUCCESS_INTEGERS = {
    "schema_version": _CHECK_SCHEMA_VERSION,
    "conversation_contract_version": CONVERSATION_CONTRACT_VERSION,
    "authenticated_version_status": 200,
    "unauthenticated_version_status": 401,
}
_SUCCESS_FLAGS = (
    "homepage_verified",
    "backend_identity_verified",
    "upstream_tls_verified",
)
_Snapshot = tuple[Optional[bytes], Optional[bytes]]


class AlertMonitorError(ValueError):
    """Fixed diagnostic for an alert operation that could not complete."""


@dataclass(frozen=True)
class Observation:
    """Sanitized assessment of one cron snapshot."""

    status: str
    checked_at: str | None = None
    exit_code: int | None = None
    frontend_revision: str = _UNKNOWN
    api_revision: str = _UNKNOWN
    frontend: str = _UNKNOWN
    upstream_tls: str = _UNKNOWN
    gpu: str = _UNKNOWN
    storage: str = _UNKNOWN


@dataclass
class _State:
    schema_version: int = _SCHEMA_VERSION
    last_observed_at: str | None = None
    last_checked_at: str | None = None
    last_run_sequence: int | None = None
    run_epoch: str | None = None
    ordering_lost: bool = False
    runs: dict[str, bool] | None = None
    incident_open: bool = False
    pending_event: dict | None = None


@dataclass(frozen=True)
class _Completion:
    key: str
    sequence: int | None
    epoch: str | None


_STATE_FIELDS = {field.name for field in fields(_State)}
_EVENT_FIELDS = {field.name for field in fields(Observation)} | {
    "kind",
    "schema_version",
    "event_id",
    "observed_at",
}


class MockSink:
    """Collect one copy per event ID in memory for CPU fixtures."""

    def __init__(self):
        self.events: dict[str, dict] = {}

    def __call__(self, event: dict) -> None:
        self.events.setdefault(event["event_id"], event)


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _timestamp(value):
    if _matches(_UTC, value):
        try:
            return datetime.fromisoformat(value[:-1] + "+00:00")
        except ValueError:
            pass
    return None


def _exit_code(value):
    return type(value) is int and 0 <= value <= 255


def _valid_sequence(value):
    return type(value) is int and 0 < value < 2**63


def _object(raw, limit):
    if not isinstance(raw, bytes) or len(raw) > limit:
        return None
    try:
        value = strict_json(raw)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _version_matches(value, version):
    return type(value) is int and value == version


def _record(raw, limit, version):
    if raw is None:
        return None, "missing"
    value = _object(raw, limit)
    if value is None:
        return None, "invalid"
    if "schema_version" in value and not _version_matches(
        value["schema_version"], version
    ):
        return None, "version"
    return value, "ok"


def _valid_epoch(value):
    return value is None or _matches(_RUN_ID, value)


def _verified_revision(value, expected):
    return (
        value if _matches(_REVISION, value) and value == expected else _UNKNOWN
    )


def _project_revisions(value, verified_revisions):
    return {
        key: _verified_revision(value.get(key), verified_revisions.get(key))
        for key in _REVISION_FIELDS
    }


def _valid_success(value):
    if value is None or value.get("status") != "frontend_checked":
        return False
    assets = value.get("assets_verified")
    return (
        type(assets) is int
        and 1 <= assets <= _MAX_HOMEPAGE_ASSETS
        and all(value.get(key) is True for key in _SUCCESS_FLAGS)
        and all(
            type(value.get(key)) is int and value[key] == expected
            for key, expected in _SUCCESS_INTEGERS.items()
        )
    )


def _inspect_output(output, checked_at, exit_code, verified_revisions):
    if exit_code:
        return Observation("checker_failed", checked_at, exit_code)
    value = _object(output, _OUTPUT_LIMIT)
    if not _valid_success(value):
        return Observation("checker_output_invalid", checked_at, exit_code)
    return Observation(
        "ok",
        checked_at,
        exit_code,
        frontend="ok",
        upstream_tls="ok",
        **_project_revisions(value, verified_revisions),
    )


def _receipt_record(receipt):
    run, status = _record(receipt, _JSON_RECORD_LIMIT, _RECEIPT_VERSION)
    if run is None:
        return None, status
    if (
        _timestamp(run.get("checked_at")) is None
        or not _exit_code(run.get("exit_code"))
        or not _matches(_DIGEST, run.get("output_sha256"))
        or ("run_id" in run and not _matches(_RUN_ID, run["run_id"]))
        or not _valid_receipt_ordering(run)
    ):
        return None, "invalid"
    return run, "ok"


def _valid_receipt_ordering(run):
    if "schema_version" in run:
        return (
            "run_epoch" in run
            and _valid_epoch(run["run_epoch"])
            and _valid_sequence(run.get("run_sequence"))
        )
    return "run_epoch" not in run and (
        "run_sequence" not in run or _valid_sequence(run["run_sequence"])
    )


def _open_cron_file(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _read_cron_file(path, limit):
    try:
        with open(path, "rb", opener=_open_cron_file) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("cron_record_unsafe")
            return stream.read(limit + 1)
    except FileNotFoundError:
        return None


def _sequence_record(raw):
    if raw and len(raw) <= 20 and raw.endswith(b"\n") and raw[:-1].isdigit():
        sequence = int(raw)
        if _valid_sequence(sequence):
            return (None, sequence), "ok"
    value, status = _record(raw, _JSON_RECORD_LIMIT, _RECEIPT_VERSION)
    if value is None:
        return None, status
    if "schema_version" in value and _valid_receipt_ordering(value):
        return (value["run_epoch"], value["run_sequence"]), "ok"
    return None, "invalid"


def _next_sequence(counter, receipt):
    if counter is None:
        if receipt is None or "run_sequence" not in receipt:
            return str(uuid4()), 1
        return receipt.get("run_epoch"), receipt["run_sequence"] + 1
    epoch, sequence = counter
    if receipt is not None and receipt.get("run_epoch") == epoch:
        sequence = max(sequence, receipt.get("run_sequence", 0))
    return epoch, sequence + 1


def _previous_output_status(path):
    try:
        raw = _read_cron_file(path, _OUTPUT_LIMIT)
    except (OSError, ValueError):
        # Prior output is diagnostic only. The canonical rename does not
        # follow symlinks and rejects a directory at the destination.
        return "invalid"
    value, status = _record(raw, _OUTPUT_LIMIT, _CHECK_SCHEMA_VERSION)
    if value is not None and "conversation_contract_version" in value:
        if not _version_matches(
            value["conversation_contract_version"],
            CONVERSATION_CONTRACT_VERSION,
        ):
            return "version"
    return status


def reserve_cron_sequence(root, temporary):
    """Reserve a sequence under the caller's cron publication lock."""
    old_receipt = _read_cron_file(root / _RUN_FILE, _JSON_RECORD_LIMIT)
    receipt, receipt_status = _receipt_record(old_receipt)
    old_counter = _read_cron_file(root / _SEQUENCE_FILE, _JSON_RECORD_LIMIT)
    counter, counter_status = _sequence_record(old_counter)
    output_status = _previous_output_status(root / _OUTPUT_FILE)
    epoch, sequence = _next_sequence(counter, receipt)
    if not _valid_sequence(sequence):
        epoch, sequence = str(uuid4()), 1
        counter_status = "exhausted"
    temporary.write_bytes(
        private_io.canonical(
            {
                "schema_version": _RECEIPT_VERSION,
                "run_epoch": epoch,
                "run_sequence": sequence,
            }
        )
    )
    temporary.replace(root / _SEQUENCE_FILE)
    return sequence, epoch, receipt_status, counter_status, output_status


def _completion(run):
    sequence = run.get("run_sequence")
    if sequence is not None:
        identity = str(sequence)
    else:
        legacy_key = f"{run['exit_code']}:{run['output_sha256']}"
        identity = run.get("run_id", legacy_key)
    return _Completion(
        sha256(identity.encode("ascii")).hexdigest(),
        sequence,
        run.get("run_epoch"),
    )


def _inspect(snapshot, now, ttl_seconds, lock_skipped, verified_revisions):
    receipt, output = snapshot
    if receipt is None or output is None:
        return Observation("heartbeat_missing"), None
    run, _ = _receipt_record(receipt)
    if run is None or not isinstance(output, bytes):
        return Observation("heartbeat_invalid"), None
    stamp = _timestamp(run["checked_at"])
    if len(output) > _OUTPUT_LIMIT or stamp > now:
        return Observation("heartbeat_invalid"), None
    checked_at = run["checked_at"]
    exit_code = run["exit_code"]
    digest = run["output_sha256"]
    if sha256(output).hexdigest() != digest:
        return Observation("digest_mismatch"), None
    completion = _completion(run)
    if (now - stamp).total_seconds() >= ttl_seconds:
        return Observation("stale", checked_at, exit_code), completion
    if lock_skipped:
        return Observation("lock_skipped", checked_at, exit_code), completion
    return (
        _inspect_output(output, checked_at, exit_code, verified_revisions),
        completion,
    )


def _sample(snapshot, retry_snapshot, inspect, now):
    start = monotonic()
    sampled_at = now
    observation, completion = inspect(snapshot, sampled_at)
    if retry_snapshot is not None:
        for delay in _RETRY_DELAYS:
            if observation.status not in _RETRYABLE:
                break
            sleep(delay)
            snapshot = retry_snapshot()
            sampled_at = now + timedelta(seconds=monotonic() - start)
            observation, completion = inspect(snapshot, sampled_at)
    return observation, completion, _utc_stamp(sampled_at)


def _valid_event_header(event, incident_open):
    kind = event["kind"]
    status = event["status"]
    if incident_open:
        transition = (
            kind == "fault" and isinstance(status, str) and status in _FAULTS
        )
    else:
        transition = kind == "recovered" and status == "ok"
    return (
        type(event["schema_version"]) is int
        and event["schema_version"] == _SCHEMA_VERSION
        and _matches(_EVENT_ID, event["event_id"])
        and _timestamp(event["observed_at"]) is not None
        and transition
    )


def _valid_event_details(event):
    return (
        all(
            value is None or predicate(value)
            for value, predicate in (
                (event["checked_at"], _timestamp),
                (event["exit_code"], _exit_code),
            )
        )
        and all(
            event[key] == _UNKNOWN or _matches(_REVISION, event[key])
            for key in _REVISION_FIELDS
        )
        and all(
            event[key] in ("ok", _UNKNOWN)
            for key in ("frontend", "upstream_tls")
        )
        and event["gpu"] == event["storage"] == _UNKNOWN
    )


def _valid_pending(event, incident_open):
    return event is None or (
        isinstance(event, dict)
        and event.keys() == _EVENT_FIELDS
        and _valid_event_header(event, incident_open)
        and _valid_event_details(event)
    )


def _valid_runs(runs, checked_at):
    return runs is None or (
        checked_at is not None
        and isinstance(runs, dict)
        and all(
            _matches(_DIGEST, key) and type(judged) is bool
            for key, judged in runs.items()
        )
    )


def _valid_run_state(value):
    sequence = value["last_run_sequence"]
    if sequence is not None and (
        not _valid_sequence(sequence) or value["runs"] is None
    ):
        return False
    return _valid_runs(value["runs"], value["last_checked_at"])


def _valid_state(value):
    return (
        value.keys() == _STATE_FIELDS
        and _version_matches(value["schema_version"], _SCHEMA_VERSION)
        and type(value["incident_open"]) is bool
        and type(value["ordering_lost"]) is bool
        and _valid_epoch(value["run_epoch"])
        and all(
            value[key] is None or _timestamp(value[key]) is not None
            for key in ("last_observed_at", "last_checked_at")
        )
        and _valid_run_state(value)
        and _valid_pending(value["pending_event"], value["incident_open"])
    )


def _state_record(fd, name):
    try:
        raw = private_io.read_file(
            fd, name, mode=0o600, max_bytes=_STATE_LIMIT
        )
    except FileNotFoundError:
        return None, "missing"
    except ValueError as error:
        if str(error) != "private_io_file_size_invalid":
            raise
        return None, "invalid"
    value, status = _record(raw, _STATE_LIMIT, _SCHEMA_VERSION)
    if value is None:
        return None, status
    value.setdefault("runs", None)
    value.setdefault("last_run_sequence", None)
    value.setdefault("run_epoch", None)
    value.setdefault("ordering_lost", False)
    if not _valid_state(value):
        return None, "invalid"
    return _State(**value), "ok"


def _read_state(fd):
    copies = []
    damaged = False
    for name in _STATE_FILES:
        state, status = _state_record(fd, name)
        copies.append(state)
        damaged |= status in ("invalid", "version")
        if status != "ok":
            _LOG.warning(
                "frontend_monitor_reset file=%s reason=%s", name, status
            )
    return copies[0] or copies[1] or _State(ordering_lost=damaged)


def _write_state_file(fd, name, encoded):
    try:
        private_io.write_file(
            fd,
            name,
            encoded,
            replace=True,
            max_bytes=_STATE_LIMIT,
        )
    except ValueError as error:
        if str(error) != "private_io_file_size_invalid":
            raise
        _repair_state_file(fd, name, encoded)


def _repair_state_file(fd, name, encoded):
    # The strict writer already verified the record bytes and target safety.
    # Replace the invalid-sized file atomically while holding the alert lock.
    temporary = ".alert-repair-" + uuid4().hex
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=fd,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=fd)


def _write_state(fd, state):
    encoded = private_io.canonical(asdict(state))
    # The primary is the commit point. Delivery starts once both copies are
    # durable, so either surviving copy can replay the same pending event ID.
    for name in reversed(_STATE_FILES):
        _write_state_file(fd, name, encoded)


def _deliver_pending(fd, state, sink, verified_revisions):
    if state.pending_event is None:
        return
    event = state.pending_event.copy()
    event.update(_project_revisions(event, verified_revisions))
    try:
        sink(event.copy())
    except Exception:
        raise AlertMonitorError("alert_sink_failed") from None
    state.pending_event = None
    _write_state(fd, state)
    _LOG.info("%s", private_io.canonical(event).decode("ascii").rstrip())


def _awaiting_update(observation):
    return Observation("awaiting_update", observation.checked_at)


def _track_legacy_run(state, observation, key):
    checked_at = observation.checked_at
    if state.last_run_sequence is not None:
        if observation.status == "ok":
            return _awaiting_update(observation)
        return observation
    if state.last_checked_at is None or checked_at > state.last_checked_at:
        state.last_checked_at = checked_at
        state.runs = {}
    elif observation.status == "ok" and state.incident_open:
        # A legacy receipt cannot establish recovery within the same second.
        return _awaiting_update(observation)
    if checked_at < state.last_checked_at:
        if observation.status in _RUN_RESULTS:
            return _awaiting_update(observation)
        return observation
    return _judge_run(state, observation, key)


def _track_run(state, observation, completion):
    if completion is None:
        return observation
    if state.ordering_lost:
        return _track_unordered(observation)
    key, sequence = completion.key, completion.sequence
    if sequence is None:
        return _track_legacy_run(state, observation, key)
    previous = state.last_run_sequence
    if previous is not None and completion.epoch != state.run_epoch:
        # Neither sequence source survived. Across epochs even a higher
        # sequence or a later wall clock cannot prove causal ordering.
        state.ordering_lost = True
        return _track_unordered(observation)
    if previous is not None and sequence < previous:
        return _awaiting_update(observation)
    if previous != sequence:
        state.last_run_sequence = sequence
        state.run_epoch = completion.epoch
        state.last_checked_at = observation.checked_at
        state.runs = {}
    return _judge_run(state, observation, key)


def _track_unordered(observation):
    return (
        _awaiting_update(observation)
        if observation.status == "ok"
        else observation
    )


def _judge_run(state, observation, key):
    # A v1 state without run identities cannot prove that a success at its
    # watermark is new. Keep failures eligible for their first judgment.
    seen = state.runs is None or key in state.runs
    if state.runs is None:
        state.runs = {}
    result = observation.status in _RUN_RESULTS
    judged = state.runs.get(key, False)
    if result and (judged or (seen and observation.status == "ok")):
        state.runs.setdefault(key, False)
        return _awaiting_update(observation)
    state.runs[key] = judged or result
    return observation


def _advance(state, observation, observed_at):
    status = observation.status
    if status in _FAULTS and not state.incident_open:
        kind = "fault"
        state.incident_open = True
    elif status == "ok" and state.incident_open:
        kind = "recovered"
        state.incident_open = False
    else:
        return observation
    state.pending_event = {
        "schema_version": _SCHEMA_VERSION,
        "event_id": uuid4().hex,
        "kind": kind,
        "observed_at": observed_at,
        **asdict(observation),
    }
    return observation


def _apply(fd, sample, observed_at, sink, verified_revisions):
    state = _read_state(fd)
    _deliver_pending(fd, state, sink, verified_revisions)
    if state.last_observed_at and observed_at < state.last_observed_at:
        raise AlertMonitorError("alert_observation_out_of_order")
    observation, completion, observed_at = sample()
    state.last_observed_at = observed_at
    observation = _track_run(state, observation, completion)
    result = _advance(state, observation, observed_at)
    _write_state(fd, state)
    _deliver_pending(fd, state, sink, verified_revisions)
    return result


def _observed_at(now, ttl_seconds, lock_skipped):
    if (
        not isinstance(now, datetime)
        or now.utcoffset() is None
        or type(ttl_seconds) is not int
        or ttl_seconds <= 0
        or type(lock_skipped) is not bool
    ):
        raise AlertMonitorError("alert_policy_invalid")
    return _utc_stamp(now)


def _utc_stamp(now):
    return (
        now.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def observe_cron(
    state_root: str | Path,
    receipt: bytes | None,
    output: bytes | None,
    *,
    now: datetime,
    ttl_seconds: int,
    sink: Callable[[dict], None],
    lock_skipped: bool = False,
    verified_revisions: Mapping[str, str] | None = None,
    retry_snapshot: Callable[[], _Snapshot] | None = None,
) -> Observation:
    """Evaluate one captured pair with a private state directory and a sink.

    The sink acknowledges a stable event ID on successful return. It must
    handle replay after an interruption between delivery and acknowledgement.
    Set lock_skipped only with independent evidence of that specific attempt.
    Supply verified_revisions from independently checked deployment identities.
    For live cron files, retry_snapshot must capture both files with bounded
    reads. Missing or unpaired files are resampled before opening an incident.
    """
    observed_at = _observed_at(now, ttl_seconds, lock_skipped)
    now = now.astimezone(timezone.utc)
    verified_revisions = verified_revisions or {}

    def inspect(snapshot, sampled_at):
        return _inspect(
            snapshot, sampled_at, ttl_seconds, lock_skipped, verified_revisions
        )

    def sample():
        return _sample((receipt, output), retry_snapshot, inspect, now)

    return _observe(state_root, sample, observed_at, sink, verified_revisions)


def observe_live(state_root, *, now, healthy, frontend_checked, sink):
    """Apply incident transitions to one new, locally executed health probe."""
    observed_at = _observed_at(now, 1, False)
    observation = Observation(
        "ok" if healthy else "checker_failed",
        checked_at=observed_at,
        frontend="ok" if healthy and frontend_checked else _UNKNOWN,
    )

    def sample():
        return observation, None, observed_at

    return _observe(state_root, sample, observed_at, sink, {})


def _observe(state_root, sample, observed_at, sink, verified_revisions):
    try:
        fd = private_io.open_directory(state_root)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return _apply(fd, sample, observed_at, sink, verified_revisions)
        finally:
            os.close(fd)
    except AlertMonitorError:
        raise
    except BlockingIOError:
        raise AlertMonitorError("alert_state_busy") from None
    except (OSError, ValueError, TypeError):
        raise AlertMonitorError("alert_state_unavailable") from None
