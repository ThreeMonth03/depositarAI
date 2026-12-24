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
        raise storage.SyncError(f"TTL: expected 0 to {MAX_TTL_SECONDS} s")


def check_profile_selection(
    profile_files,
    profile_set,
    profile_baseline_bundle,
    carry_profiles=False,
    require_unchanged_profiles=False,
    baseline=None,
):
    paths = (str, Path)
    chosen = profile_files or profile_set is not None
    for rule, passed in {
        "profile_files: expected a list of at most 20": (
            isinstance(profile_files, (list, tuple))
            and len(profile_files) <= 20
        ),
        "profile_set: expected a path, and no profile_files": (
            profile_set is None
            or isinstance(profile_set, paths)
            and not profile_files
        ),
        "profile_baseline_bundle: expected a path, and a profile_set": (
            profile_baseline_bundle is None
            or isinstance(profile_baseline_bundle, paths)
            and profile_set is not None
        ),
        "carry_profiles: expected a baseline, and no other profiles": (
            carry_profiles is False
            or (carry_profiles is True and baseline is not None and not chosen)
        ),
        "require_unchanged_profiles: expected carry_profiles too": (
            require_unchanged_profiles in (False, carry_profiles)
            and type(require_unchanged_profiles) is bool
        ),
    }.items():
        if not passed:
            raise storage.SyncError(rule)
    if chosen:
        # A wrong file must not be noticed only after the download.
        from depositarai.operations.documents import enrichment

        enrichment.check_files(
            profile_files, profile_set, profile_baseline_bundle
        )
