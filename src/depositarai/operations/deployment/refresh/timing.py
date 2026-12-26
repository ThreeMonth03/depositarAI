"""Admit a start and reserve time for verification and recovery."""

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .record import (
    start_on,
)

PREPARE_BUDGET = timedelta(minutes=65)
PROMOTE_AFTER, PROMOTE_BEFORE = timedelta(minutes=70), timedelta(minutes=75)
VERIFY_RESERVE = 120
ROLLBACK_RESERVE = 60


class StartWindowMissedError(ValueError):
    """The refresh was on time before it took the lock."""


class RefreshDeferredError(Exception):
    """A phase ran out of time before the Service could be switched."""


@dataclass(frozen=True)
class RefreshWindow:
    prepare_end: datetime
    promote_start: datetime
    promote_end: datetime


def window(now: datetime):
    start = start_on(now)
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
