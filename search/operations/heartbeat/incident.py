"""Persist local incident transitions for heartbeat probes."""

from contextlib import suppress
from datetime import datetime
import logging
import os
import re
from uuid import uuid4

from search.operations.shared import private_io
from search.serialization import strict_json


# Preserve the logger name used by the original heartbeat observer.
_LOG = logging.getLogger("search.operations.deployment.frontend.alert")
_STATE_FILES = ("alert-state.json", "alert-state-backup.json")
STATE_LIMIT = 64 * 1024
_EVENT_ID = re.compile(r"[0-9a-f]{32}")
_UTC = re.compile(r"[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z")
_STATE_DEFAULTS = {
    "schema_version": 1,
    "last_observed_at": None,
    "incident_open": False,
    "pending_event": None,
}


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def timestamp(value):
    if matches(_UTC, value):
        try:
            return datetime.fromisoformat(value[:-1] + "+00:00")
        except ValueError:
            pass
    return None


def _state_record(fd, name, decode):
    try:
        raw = private_io.read_file(fd, name, mode=0o600, max_bytes=STATE_LIMIT)
    except FileNotFoundError:
        return None, "missing"
    except ValueError as error:
        if str(error) != "private_io_file_size_invalid":
            raise
        return None, "invalid"
    return decode(raw)


def read_state(fd, decode):
    copies = []
    damaged = False
    for name in _STATE_FILES:
        state, status = _state_record(fd, name, decode)
        copies.append(state)
        damaged |= status in ("invalid", "version")
        if status != "ok":
            _LOG.warning(
                "frontend_monitor_reset file=%s reason=%s", name, status
            )
    return copies[0] or copies[1], damaged


def _write_state_file(fd, name, encoded):
    try:
        private_io.write_file(
            fd,
            name,
            encoded,
            replace=True,
            max_bytes=STATE_LIMIT,
        )
    except ValueError as error:
        if str(error) != "private_io_file_size_invalid":
            raise
        _repair_state_file(fd, name, encoded)


def _repair_state_file(fd, name, encoded):
    # Keep the damaged file visible until its replacement can be published.
    temporary = ".alert-repair-" + uuid4().hex
    try:
        private_io.write_file(fd, temporary, encoded, max_bytes=STATE_LIMIT)
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=fd)


def write_state(fd, value):
    # Preserve the previous heartbeat runner’s state format on rollback.
    encoded = private_io.canonical({"last_checked_at": None, **value})
    # The primary is the commit point. Delivery starts once both copies are
    # durable, so either surviving copy can replay the same pending event ID.
    for name in reversed(_STATE_FILES):
        _write_state_file(fd, name, encoded)


def log_event(event):
    _LOG.info("%s", private_io.canonical(event).decode("ascii").rstrip())


def _event(incident_open, observed_at, frontend_checked, event_id):
    return {
        "schema_version": 1,
        "event_id": event_id,
        "kind": "fault" if incident_open else "recovered",
        "status": "checker_failed" if incident_open else "ok",
        "observed_at": observed_at,
        "checked_at": observed_at,
        "exit_code": None,
        "frontend_revision": "unknown",
        "api_revision": "unknown",
        "frontend": "ok"
        if not incident_open and frontend_checked
        else "unknown",
        "upstream_tls": "unknown",
        "gpu": "unknown",
        "storage": "unknown",
    }


def _valid_pending(event, incident_open):
    if event is None:
        return True
    if type(event) is not dict:
        return False
    observed_at, event_id = event.get("observed_at"), event.get("event_id")
    return (
        timestamp(observed_at) is not None
        and matches(_EVENT_ID, event_id)
        and type(event.get("schema_version")) is int
        and event
        == _event(
            incident_open, observed_at, event.get("frontend") == "ok", event_id
        )
    )


def _decode_live_state(raw):
    try:
        value = strict_json(raw)
    except (ValueError, RecursionError):
        return None, "invalid"
    if type(value) is not dict or not _STATE_DEFAULTS.keys() <= value.keys():
        return None, "invalid"
    if (
        type(value["schema_version"]) is not int
        or value["schema_version"] != 1
    ):
        return None, "version"
    observed = value["last_observed_at"]
    if (
        type(value["incident_open"]) is not bool
        or (observed is not None and timestamp(observed) is None)
        or not _valid_pending(value["pending_event"], value["incident_open"])
    ):
        return None, "invalid"
    return {key: value[key] for key in _STATE_DEFAULTS}, "ok"


def _finish_pending(fd, state, transitions):
    if (event := state["pending_event"]) is not None:
        state["pending_event"] = None
        write_state(fd, state)
        log_event(event)
        transitions.append(event["kind"])


def observe_live(fd, *, observed_at, healthy, frontend_checked):
    """Record a new local probe while the caller holds the incident lock."""
    state, _ = read_state(fd, _decode_live_state)
    state = state or _STATE_DEFAULTS.copy()
    transitions = []
    _finish_pending(fd, state, transitions)
    previous = state["last_observed_at"]
    if previous is not None and observed_at < previous:
        raise ValueError("alert_observation_out_of_order")
    state["last_observed_at"] = observed_at
    incident_open = not healthy
    if incident_open != state["incident_open"]:
        state["incident_open"] = incident_open
        state["pending_event"] = _event(
            incident_open, observed_at, frontend_checked, uuid4().hex
        )
    write_state(fd, state)
    _finish_pending(fd, state, transitions)
    return transitions
