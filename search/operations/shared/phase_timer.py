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


def include(timings: dict[str, PhaseTiming]):
    """Include phase totals from a subordinate operation or worker."""
    current = _CURRENT.get()
    if current is not None:
        for name, observed in timings.items():
            row = current.setdefault(name, {"count": 0, "ms": 0})
            row["count"] += observed["count"]
            row["ms"] += observed["ms"]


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


@contextlib.contextmanager
def entering(name, manager):
    """Enter ``manager``, recording only its setup as phase ``name``.

    The caller's body and the manager's exit are not part of the phase. A
    failed setup is still recorded before its error propagates.
    """
    with contextlib.ExitStack() as stack:
        with phase(name):
            value = stack.enter_context(manager)
        yield value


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
