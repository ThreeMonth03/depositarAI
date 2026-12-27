"""Measurements shared by a turn's concurrent model workers."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Lock


@dataclass
class _Totals:
    attempts: int = 0
    waits: int = 0
    services: int = 0
    queue_ms: float = 0
    service_ms: float = 0

    # Sum every attempt in the turn. A missing measurement leaves that
    # total unset, including service time when a call never got a slot.
    def fields(self):
        return {
            "attempts": self.attempts,
            "queue_ms": round(self.queue_ms, 3)
            if self.waits == self.attempts
            else None,
            "service_ms": round(self.service_ms, 3)
            if self.services == self.attempts
            else None,
        }


class ModelCalls:
    def __init__(self):
        self._lock = Lock()
        self._totals: dict[str, _Totals] = {}
        self.retry_reason: str | None = None

    def start(self, role: str):
        with self._lock:
            self._totals.setdefault(role, _Totals()).attempts += 1

    def finish(self, role: str, queue_ms: float, service_ms: float | None):
        with self._lock:
            totals = self._totals[role]
            totals.waits += 1
            totals.queue_ms += queue_ms
            if service_ms is not None:
                totals.services += 1
                totals.service_ms += service_ms

    def snapshot(self):
        """Freeze the turn before a timed-out worker can finish late."""
        with self._lock:
            return {
                role: totals.fields() for role, totals in self._totals.items()
            }


current_calls: ContextVar[ModelCalls | None] = ContextVar(
    "current_calls", default=None
)
planning = ContextVar("planning", default=False)


@contextmanager
def planner_attempt(reason: str | None):
    """Count a proposal even if the adapter never reaches a model slot."""
    if (calls := current_calls.get()) is not None:
        calls.start("planner")
        calls.retry_reason = reason
    token = planning.set(True)
    try:
        yield
    finally:
        planning.reset(token)
