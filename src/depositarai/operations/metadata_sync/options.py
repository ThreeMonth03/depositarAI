"""Check the options of a sync before it writes anything."""

from __future__ import annotations

import math
from dataclasses import dataclass

from . import storage

MAX_TTL_SECONDS = 7 * 86400


def check_ttl(ttl_seconds: float):
    if (
        type(ttl_seconds) not in (int, float)
        or not math.isfinite(ttl_seconds)
        or not 0 <= ttl_seconds <= MAX_TTL_SECONDS
    ):
        raise storage.SyncError(f"TTL: expected 0 to {MAX_TTL_SECONDS} s")


@dataclass(frozen=True)
class SyncPolicy:
    ttl_seconds: float = 0
    force: bool = False
    retry_source: bool = False
    outer_deadline: float | None = None
