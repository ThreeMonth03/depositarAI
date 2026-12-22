"""Record each scheduled refresh for the host heartbeat to check.

The refresh and the heartbeat run under different accounts. The record holds
only a status and a time, so every local account may read it. Its directory
belongs to the refresh account, which is the only one that can write there.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from search.serialization import canonical_json, strict_json

STATUS_FILE = Path("/var/lib/depositarai-refresh-status/last-run.json")
HEALTHY = {"refreshed", "unchanged", "deferred", "skipped"}
# A scheduled start that hits one of these did no work that night.
NEVER_STARTED = {"outside_start_window", "product_operation_busy"}
# A run may end between 19:30 and 20:48 UTC, so two records in a row are at
# most 25 h 18 min apart. A stopped timer or a killed run leaves a gap.
RUN_LIMIT = timedelta(hours=26)
_INVALID = (OSError, ValueError, TypeError, KeyError, RecursionError)


def _read():
    return strict_json(STATUS_FILE.read_bytes())


def _previous():
    try:
        previous = _read()
    except _INVALID:
        return {}
    return previous if isinstance(previous, dict) else {}


def _publish(result):
    now = datetime.now(timezone.utc)
    if result.get("reason") == "already_started" and str(
        _previous().get("ended_at")
    ).startswith(now.date().isoformat()):
        # Keep the outcome of the run that did tonight's work.
        return
    status = {"status": result["status"], "ended_at": now.isoformat()}
    temporary = STATUS_FILE.with_suffix(".tmp")
    temporary.write_bytes(canonical_json(status))
    temporary.chmod(0o644)
    temporary.replace(STATUS_FILE)


def record(result):
    """Publish a scheduled result and return it with its final status.

    A failed write leaves the refresh result alone. The missing or old record
    then raises the alert.
    """
    if result.get("reason") in NEVER_STARTED:
        result = {**result, "status": "failed"}
    try:
        _publish(result)
    except OSError as error:
        detail = type(error).__name__
        print(f"k3s_refresh_status_write_failed {detail}", file=sys.stderr)
    return result


def check():
    """Return ``ok``, or a fixed code when the refresh needs attention."""
    now = datetime.now(timezone.utc)
    try:
        status = _read()
        ended = datetime.fromisoformat(status["ended_at"])
        if ended > now:
            return "refresh_unavailable"
        if status["status"] not in HEALTHY:
            return "refresh_failed"
        return "refresh_overdue" if now - ended > RUN_LIMIT else "ok"
    except _INVALID:
        return "refresh_unavailable"
