"""Finite budgets shared by runtime and packaging validation."""

import hashlib
from dataclasses import asdict, dataclass

from depositarai.environment import number_fault
from depositarai.limits import DEFAULT_TRACE_TTL, LIMITS
from depositarai.private_io import canonical

MAXIMA = {
    "max_turns": 100,
    "max_sessions": 10000,
    "max_event_bytes": 1073741824,
}


@dataclass(frozen=True)
class TraceLimits:
    ttl_seconds: int = DEFAULT_TRACE_TTL
    max_turns: int = LIMITS["searchQuestions"]
    max_event_bytes: int = 1048576
    max_session_bytes: int = 8388608
    max_total_bytes: int = 104857600
    queue_items: int = 16
    queue_bytes: int = 16777216
    max_sessions: int = LIMITS["sharedRecords"]
    shutdown_seconds: float = 1.0

    def __post_init__(self):
        for name, value in asdict(self).items():
            if name != "shutdown_seconds":
                fault = number_fault(value, 1, MAXIMA.get(name, 1073741824))
            elif type(value) in {float, int} and 0 < value <= 10:
                fault = None
            else:
                fault = "expected a number above 0 and at most 10"
            if fault:
                variable = "WEB_TRACE_" + name.upper()
                raise ValueError(f"{name} ({variable}): {fault}")

    def digest(self):
        return hashlib.sha256(canonical(asdict(self))).hexdigest()
