"""Check the options of a sync before it writes anything."""

import math
from pathlib import Path

from depositarai.operations.metadata_sync import storage

MAX_TTL_SECONDS = 7 * 86400


def check_ttl(ttl_seconds):
    if (
        type(ttl_seconds) not in (int, float)
        or not math.isfinite(ttl_seconds)
        or not 0 <= ttl_seconds <= MAX_TTL_SECONDS
    ):
        raise storage.SyncError("TTL is outside its bounded policy")


def check_profile_selection(
    profile_files,
    profile_set,
    profile_baseline_bundle,
    carry_profiles=False,
    require_unchanged_profiles=False,
    baseline=None,
):
    if (
        not isinstance(profile_files, (list, tuple))
        or len(profile_files) > 20
        or profile_set is not None
        and not isinstance(profile_set, (str, Path))
        or profile_files
        and profile_set is not None
        or profile_baseline_bundle is not None
        and (
            not isinstance(profile_baseline_bundle, (str, Path))
            or profile_set is None
        )
        or type(carry_profiles) is not bool
        or type(require_unchanged_profiles) is not bool
        or require_unchanged_profiles
        and not carry_profiles
        or carry_profiles
        and (baseline is None or profile_files or profile_set is not None)
    ):
        raise storage.SyncError(
            "profile selection is outside its bounded policy"
        )
