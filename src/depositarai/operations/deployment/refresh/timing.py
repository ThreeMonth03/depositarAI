"""Admit a start and reserve time for verification and recovery."""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from depositarai.operations.deployment.release.commands import _require

from .record import (
    START,
    start_on,
)

# At half past, the hourly check for withdrawn datasets has given back the lock
# that the refresh and find-facts need. A later night would end on another day.
STARTS = [f"{START.replace(hour=hour):%H:%M}" for hour in range(20)]

PREPARE_BUDGET = timedelta(minutes=65)
PROMOTE_AFTER, PROMOTE_BEFORE = timedelta(minutes=70), timedelta(minutes=75)
VERIFY_RESERVE = 120
ROLLBACK_RESERVE = 60


class StartWindowMissedError(ValueError):
    """The refresh was on time before it took the lock."""


class RefreshDeferredError(Exception):
    """The refresh ran out of time before switching the API Service."""


@dataclass(frozen=True)
class RefreshWindow:
    prepare_end: datetime
    promote_start: datetime
    promote_end: datetime


def start_time(refresh: Mapping[str, Any] | None):
    """Read the start from the settings of the site or of the refresh."""
    if not refresh or refresh.get("start") is None:
        return START
    _require(
        refresh["start"] in STARTS,
        "refresh.start: expected a time in UTC at half past an hour, from "
        f'"{STARTS[0]}" to "{STARTS[-1]}".',
    )
    return START.fromisoformat(refresh["start"])


def window(now: datetime, refresh: Mapping[str, Any] | None = None):
    start = start_on(now, start_time(refresh))
    if not start <= now < start + timedelta(minutes=2):
        return None
    return RefreshWindow(
        start + PREPARE_BUDGET, start + PROMOTE_AFTER, start + PROMOTE_BEFORE
    )


def wait_for_promotion(schedule: RefreshWindow, deadline: float):
    now = datetime.now(timezone.utc)
    delay = (schedule.promote_start - now).total_seconds()
    if time.monotonic() + max(0, delay) >= deadline - VERIFY_RESERVE:
        raise RefreshDeferredError("promotion_window_missed")
    if delay > 0:
        time.sleep(delay)


def promotion_deadline(schedule: RefreshWindow, deadline: float):
    now = datetime.now(timezone.utc)
    tick = time.monotonic()
    wall_seconds = (schedule.promote_end - now).total_seconds()
    deadline = min(deadline, tick + wall_seconds)
    if not (
        schedule.promote_start <= now and tick < deadline - VERIFY_RESERVE
    ):
        raise RefreshDeferredError("promotion_window_missed")
    return deadline
