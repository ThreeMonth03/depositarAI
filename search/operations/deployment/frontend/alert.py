"""Replay archived cron checker receipts and report incident transitions."""

from __future__ import annotations

import fcntl
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from search.operations.heartbeat import incident
from search.operations.heartbeat.incident import matches as _matches
from search.operations.heartbeat.incident import timestamp as _timestamp
from search.operations.shared import private_io
from search.serialization import strict_json

_JSON_RECORD_LIMIT = 4096
_OUTPUT_LIMIT = 128 * 1024
_SCHEMA_VERSION = 1
_RECEIPT_VERSION = 1
# Versions used by the archived checker and the previous observer.
_CHECK_SCHEMA_VERSION = 3
_CHECK_CONVERSATION_VERSIONS = (12, 15)
_MAX_HOMEPAGE_ASSETS = 8
_UNKNOWN = "unknown"
_REVISION = re.compile(r"[0-9a-f]{40}")
_EVENT_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_RUN_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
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
    "authenticated_version_status": 200,
    "unauthenticated_version_status": 401,
}
_SUCCESS_FLAGS = (
    "homepage_verified",
    "backend_identity_verified",
    "upstream_tls_verified",
)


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
    contract = value.get("conversation_contract_version")
    return (
        type(assets) is int
        and 1 <= assets <= _MAX_HOMEPAGE_ASSETS
        and type(contract) is int
        and contract in _CHECK_CONVERSATION_VERSIONS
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
    run, _ = _record(receipt, _JSON_RECORD_LIMIT, _RECEIPT_VERSION)
    if run is None:
        return None
    if (
        _timestamp(run.get("checked_at")) is None
        or not _exit_code(run.get("exit_code"))
        or not _matches(_DIGEST, run.get("output_sha256"))
        or ("run_id" in run and not _matches(_RUN_ID, run["run_id"]))
        or not _valid_receipt_ordering(run)
    ):
        return None
    return run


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


def _inspect(snapshot, now, ttl_seconds, lock_skipped, verified_revisions):
    receipt, output = snapshot
    if receipt is None or output is None:
        return Observation("heartbeat_missing"), None
    run = _receipt_record(receipt)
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
    if (now - stamp).total_seconds() >= ttl_seconds:
        return Observation("stale", checked_at, exit_code), run
    if lock_skipped:
        return Observation("lock_skipped", checked_at, exit_code), run
    return (
        _inspect_output(output, checked_at, exit_code, verified_revisions),
        run,
    )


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


def _decode_state(raw):
    value, status = _record(raw, incident.STATE_LIMIT, _SCHEMA_VERSION)
    if value is None:
        return None, status
    value.setdefault("runs", None)
    value.setdefault("last_run_sequence", None)
    value.setdefault("run_epoch", None)
    value.setdefault("ordering_lost", False)
    if not _valid_state(value):
        return None, "invalid"
    return _State(**value), "ok"


def _deliver_pending(fd, state, sink, verified_revisions):
    if state.pending_event is None:
        return
    event = state.pending_event.copy()
    event.update(_project_revisions(event, verified_revisions))
    try:
        sink(event.copy())
    except Exception:  # noqa: BLE001
        # Classify every delivery callback failure with a fixed code.
        raise AlertMonitorError("alert_sink_failed") from None
    state.pending_event = None
    incident.write_state(fd, asdict(state))
    incident.log_event(event)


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
    if checked_at >= state.last_checked_at:
        return _judge_run(state, observation, key)
    if observation.status in _RUN_RESULTS:
        return _awaiting_update(observation)
    return observation


def _track_run(state, observation, run):
    if run is None:
        return observation
    if state.ordering_lost:
        return _track_unordered(observation)
    sequence = run.get("run_sequence")
    if sequence is None:
        identity = run.get(
            "run_id", f"{run['exit_code']}:{run['output_sha256']}"
        )
        return _track_legacy_run(state, observation, _run_key(identity))
    epoch = run.get("run_epoch")
    previous = state.last_run_sequence
    if previous is not None and epoch != state.run_epoch:
        # Neither sequence source survived. Across epochs even a higher
        # sequence or a later wall clock cannot prove causal ordering.
        state.ordering_lost = True
        return _track_unordered(observation)
    if previous is not None and sequence < previous:
        return _awaiting_update(observation)
    if previous != sequence:
        state.last_run_sequence = sequence
        state.run_epoch = epoch
        state.last_checked_at = observation.checked_at
        state.runs = {}
    return _judge_run(state, observation, _run_key(str(sequence)))


def _run_key(identity):
    return sha256(identity.encode("ascii")).hexdigest()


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
        return
    state.pending_event = {
        "schema_version": _SCHEMA_VERSION,
        "event_id": uuid4().hex,
        "kind": kind,
        "observed_at": observed_at,
        **asdict(observation),
    }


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


def replay_cron_receipt(
    state_root: str | Path,
    receipt: bytes | None,
    output: bytes | None,
    *,
    now: datetime,
    ttl_seconds: int,
    sink: Callable[[dict], None],
    lock_skipped: bool = False,
    verified_revisions: Mapping[str, str] | None = None,
) -> Observation:
    """Interpret one captured pair offline using a separate private state root.

    The sink acknowledges a stable event ID and must handle replay.
    Set lock_skipped only with independent evidence of that specific attempt.
    Supply verified_revisions from independently checked deployment identities.
    """
    observed_at = _observed_at(now, ttl_seconds, lock_skipped)
    verified_revisions = verified_revisions or {}
    try:
        fd = private_io.open_directory(state_root)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state, damaged = incident.read_state(fd, _decode_state)
            state = state or _State(ordering_lost=damaged)
            _deliver_pending(fd, state, sink, verified_revisions)
            if state.last_observed_at and observed_at < state.last_observed_at:
                raise AlertMonitorError("alert_observation_out_of_order")
            observation, run = _inspect(
                (receipt, output),
                now.astimezone(timezone.utc),
                ttl_seconds,
                lock_skipped,
                verified_revisions,
            )
            state.last_observed_at = observed_at
            observation = _track_run(state, observation, run)
            _advance(state, observation, observed_at)
            incident.write_state(fd, asdict(state))
            _deliver_pending(fd, state, sink, verified_revisions)
            return observation
        finally:
            os.close(fd)
    except AlertMonitorError:
        raise
    except BlockingIOError:
        raise AlertMonitorError("alert_state_busy") from None
    except (OSError, ValueError, TypeError):
        raise AlertMonitorError("alert_state_unavailable") from None
