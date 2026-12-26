"""Catalog refresh limits and sync outcomes shared by both operators."""

from __future__ import annotations

from collections.abc import Mapping, Set
from typing import Any

DEFAULT_MAX_MISSING = 20
DEFAULT_MAX_CHANGED = 200

_PAGE = "docs/guide/operations/nightly-refresh.md"
_WITHDRAW_PAGE = "docs/guide/operations/withdraw-a-dataset.md"
# The limits that an operator can accept.
ACCEPTABLE = {
    "refresh_missing_limit",
    "refresh_changed_limit",
    "withdrawal_missing_limit",
}
_ACCEPT = (
    "Look at the source. If it really changed that much, accept the change "
    "with: scripts/depositarai.py k3s-difference "
    f"(see {_PAGE}#accept-a-large-change)"
)
_NEEDS_NEW_INDEX = {
    "refresh_count_anomaly",
    "catalog_embedding_identity_changed",
    "catalog_datasets_to_embed_limit",
    # Remove after 2027-03-31: reports from the previous release.
    "catalog_shadow_cache_miss_limit",
}
# Only fixed codes may pass from the scheduled result to the site command.
PAUSE_REASONS = (
    ACCEPTABLE
    | _NEEDS_NEW_INDEX
    | {
        "catalog_rejected",
        "refresh_recipe_changed",
        "refresh_unconfirmed_missing",
    }
)
_LOOK_UP = (
    "Look up the cause, repair it, and run the command again "
    f"(see {_WITHDRAW_PAGE}#if-it-cant-be-taken-out)"
)
_BUILD = (
    "If this change is right, build a new index "
    f"(see {_PAGE}#when-the-index-must-be-built-again)"
)
# The other reasons, such as too little time, need nobody.
FILE_REASONS = {
    "files_reader_failed",
    "files_reader_not_started",
    "files_source_refused",
    "files_step_failed",
}
_FILES = (
    "The refresh worked, but it couldn't read the files of new datasets. If "
    f"this stays for several nights, see {_PAGE}#files-of-new-datasets"
)


def next_step(result: Mapping[str, Any]):
    """Return what to do about the limit in this result.

    The texts are fixed, because every account of the host can read them.
    A night that worked can still have a problem with the files.
    """
    code = result.get("error_code") or result.get("reason")
    if code == "k3s_refresh_journal_missing":
        return {
            "next_step": (
                "Rollback needs refresh.json in the refresh root. "
                "Check the root and the running catalog before restoring "
                "a copy of the journal."
            )
        }
    if code == "k3s_refresh_revision_mismatch":
        return {
            "next_step": (
                "The checkout revision differs from the one recorded for "
                "the active catalog. Compare the running release and the "
                "refresh checkout (see docs/guide/operations/"
                "release.md#finish)."
            )
        }
    if code == "k3s_refresh_slot_pending" or result.get("stage") == "commit":
        return {
            "next_step": (
                "Finish the interrupted refresh before trying again "
                "(see docs/guide/operations/recovery.md"
                "#finish-an-interrupted-refresh)"
            )
        }
    if code == "refresh_recipe_changed":
        return {
            "next_step": (
                "The previous catalog has an older or unknown recipe. "
                "Check both catalogs with k3s-difference before you let "
                f"the refresh delete it (see {_PAGE}#it-has-paused)."
            )
        }
    if code in ACCEPTABLE:
        return {"next_step": _ACCEPT}
    if code == "k3s_visibility_blocked":
        return {"next_step": _LOOK_UP}
    if code == "catalog_rejected":
        return {
            "next_step": (
                "Check the source and serving catalog. When safe, run "
                "k3s-refresh CONFIG --resume (see docs/guide/operations/"
                "recovery.md#leave-a-wrong-catalog)."
            )
        }
    if code in _NEEDS_NEW_INDEX:
        return {"next_step": _BUILD}
    stopped_by = (result.get("files") or {}).get("stopped_by")
    if code is None and f"files_{stopped_by}" in FILE_REASONS:
        code = f"files_{stopped_by}"
    if code in FILE_REASONS:
        return {"reason": code, "next_step": _FILES}
    return {}


def review(
    diff: Mapping[str, Any],
    max_missing: int,
    max_changed: int,
    *,
    explicit_profiles: bool = False,
    waived: Set[str] = frozenset(),
):
    """Decide what a sync diff against the routed bundle allows.

    The reasons that nobody can accept come first, so that an operator
    doesn't accept something in vain. Missing datasets are next: a source
    outage that hides datasets must not withdraw them from search.

    With automatic carry-forward, profile losses are part of the document
    diff and count toward the same limit as other changes. Explicit profile
    selections still pause for review when they alter existing context.

    :param waived: Datasets that don't count toward a limit, because an
        operator accepted them or the source confirmed that they are gone.
    :return: ``(status, reason, counts)``; ``status`` is ``changed``,
        ``unchanged`` or ``paused`` and ``reason`` names a pause.
    """
    counts = {key: len(diff[key]) for key in ("added", "missing", "changed")}
    if diff["status"] == "no_search_change":
        return "unchanged", None, counts
    missing = set(diff["missing"]) - waived
    changed = {item["dataset_id"] for item in diff["changed"]} - waived
    checks = (
        (diff["status"] == "review_required", "refresh_baseline_missing"),
        (
            "dataset_count_more_than_doubled" not in diff["review_reasons"],
            "refresh_count_anomaly",
        ),
        (len(missing) <= max_missing, "refresh_missing_limit"),
        (len(changed) <= max_changed, "refresh_changed_limit"),
        (
            not explicit_profiles
            or not any(
                "resource_context" in item["fields"]
                for item in diff["changed"]
            ),
            "refresh_profiles_changed",
        ),
    )
    for passed, reason in checks:
        if not passed:
            return "paused", reason, counts
    return "changed", None, counts


def skipped():
    """The result when another product operation holds the lock."""
    return {
        "schema_version": 1,
        "status": "skipped",
        "reason": "product_operation_busy",
    }
