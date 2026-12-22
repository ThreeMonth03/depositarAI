"""Wall-clock durations of named operation phases.

Timings exist only for the printed operator report. Sealed records never
contain them, so repeated verification still compares identical bytes.
Durations are inclusive: a phase nested inside another counts in both.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import inspect
import time
from typing import TypedDict


class PhaseTiming(TypedDict):
    count: int
    ms: int


_CURRENT: contextvars.ContextVar[dict[str, PhaseTiming] | None] = (
    contextvars.ContextVar("phase_timings", default=None)
)


@contextlib.contextmanager
def recording():
    """Collect phases entered in this context into the yielded dictionary."""
    timings: dict[str, PhaseTiming] = {}
    token = _CURRENT.set(timings)
    try:
        yield timings
    finally:
        _CURRENT.reset(token)


@contextlib.contextmanager
def phase(name: str):
    timings = _CURRENT.get()
    if timings is None:
        yield
        return
    started = time.monotonic()
    try:
        yield
    finally:
        row = timings.setdefault(name, {"count": 0, "ms": 0})
        row["count"] += 1
        row["ms"] += round((time.monotonic() - started) * 1000)


def timed(name):
    """Record every call of the decorated function as phase ``name``."""

    def decorate(function):
        # Calling a generator function only creates the generator; its work
        # runs later, outside this wrapper, and would be timed as zero.
        if inspect.isgeneratorfunction(function):
            raise TypeError("time the work inside a generator with phase()")

        @functools.wraps(function)
        def wrapper(*arguments, **options):
            with phase(name):
                return function(*arguments, **options)

        return wrapper

    return decorate
