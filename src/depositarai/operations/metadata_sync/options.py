"""Check the options of a sync before it writes anything."""

import math

from depositarai.operations.metadata_sync import storage

MAX_TTL_SECONDS = 7 * 86400


def check_ttl(ttl_seconds):
    if (
        type(ttl_seconds) not in (int, float)
        or not math.isfinite(ttl_seconds)
        or not 0 <= ttl_seconds <= MAX_TTL_SECONDS
    ):
        raise storage.SyncError(f"TTL: expected 0 to {MAX_TTL_SECONDS} s")
