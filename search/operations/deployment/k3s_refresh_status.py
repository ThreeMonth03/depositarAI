"""Handle the refresh CLI and publish its scheduled outcome."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

from search.operations.deployment import k3s_release_units
from search.operations.shared import (
    private_io,
    refresh_status,
    source_identity,
)

_CALENDAR = r"\{ OnCalendar=\*-\*-\* 19:30:00 UTC ; next_elapse=[^{}]+ \}"


def _systemd_time(value):
    if not value.endswith(" UTC"):
        raise ValueError("refresh_status_systemd_time")
    return datetime.fromisoformat(value[4:-4]).replace(tzinfo=timezone.utc)


def _elapse():
    try:
        timer = k3s_release_units.show(
            k3s_release_units.TIMER,
            "ActiveState",
            "SubState",
            "UnitFileState",
            "TimersCalendar",
            "NextElapseUSecRealtime",
        )
        reported = _systemd_time(timer["NextElapseUSecRealtime"]).isoformat()
        if (
            timer["ActiveState"] != "active"
            or timer["UnitFileState"] != "enabled"
            or not re.fullmatch(_CALENDAR, timer["TimersCalendar"])
        ):
            return reported, "unavailable"
        return reported, timer["SubState"]
    except (OSError, ValueError):
        return None, "unavailable"


def _revision():
    try:
        result = source_identity.run_captured_command(
            ["git", "rev-parse", "HEAD"], timeout=3
        )
    except (OSError, subprocess.SubprocessError):
        return None
    revision = result.stdout.strip()
    if result.returncode == 0 and re.fullmatch("[0-9a-f]{40}", revision):
        return revision
    return None


def _keep_record(fd, name, started, invocation, *, interrupted):
    with suppress(OSError, ValueError, TypeError, KeyError, RecursionError):
        prior = refresh_status.read_record(fd, name)
        if type(prior) is not dict:
            return False
        if interrupted:
            return (
                invocation is not None
                and prior.get("invocation_id") == invocation
            )
        return (
            prior["outcome"] in refresh_status.OUTCOME_CODES
            and datetime.fromisoformat(prior["started_at"]).date()
            == started.date()
        )
    return False


def write(
    outcome, started, ended, *, interrupted=False, already_started=False
):
    """Publish even when the catalog writer lock was unavailable."""
    path = refresh_status.PATH
    elapse, timer_state = _elapse()
    invocation = os.environ.get("INVOCATION_ID")
    record = {
        "outcome": outcome,
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
        "revision": _revision(),
        "next_elapse": elapse,
        "timer_state": timer_state,
        "invocation_id": invocation,
    }
    fd = private_io.open_directory(
        path.parent, mode=refresh_status.DIRECTORY_MODE
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if (interrupted or already_started) and _keep_record(
            fd, path.name, started, invocation, interrupted=interrupted
        ):
            return
        private_io.write_json(
            fd,
            path.name,
            record,
            replace=True,
            max_bytes=refresh_status.MAX_BYTES,
            mode=refresh_status.FILE_MODE,
        )
    finally:
        os.close(fd)


def record_interruption():
    """Record a timeout, signal or launch failure after ExecStart stops."""
    if os.environ.get("SERVICE_RESULT") in (None, "success"):
        return 0
    ended = datetime.now(timezone.utc)
    try:
        service = k3s_release_units.show(
            k3s_release_units.SERVICE, "ExecMainStartTimestamp"
        )
        started = _systemd_time(service["ExecMainStartTimestamp"])
    except (OSError, ValueError):
        started = ended
    write("failed", started, ended, interrupted=True)
    return 0


def _scheduled_result(result, exit_code, started):
    reason = result.get("reason")
    if reason == "outside_start_window":
        result["status"] = "failed"
        outcome, exit_code = "late", 1
    elif reason == "product_operation_busy":
        outcome = "lock_busy"
    else:
        outcome = "failed" if exit_code else result["status"]
    try:
        write(
            outcome,
            started,
            datetime.now(timezone.utc),
            already_started=reason == "already_started",
        )
    except (OSError, ValueError):
        print("refresh_status_write_failed", file=sys.stderr)
        return 1
    return exit_code


def run_cli(argv, execute, *, description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("config", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rollback", action="store_true")
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--scheduled", action="store_true")
    mode.add_argument("--record-interruption", action="store_true")
    args = parser.parse_args(argv)
    if args.record_interruption:
        return record_interruption()
    started = datetime.now(timezone.utc)
    result, exit_code = execute(args)
    exit_code = exit_code or int(result["status"] == "paused")
    if args.scheduled:
        exit_code = _scheduled_result(result, exit_code, started)
    print(json.dumps(result))
    return exit_code
