"""Catalog refresh limits and sync outcomes shared by both operators."""

DEFAULT_MAX_MISSING = 20
DEFAULT_MAX_CHANGED = 200

_PAGE = "docs/guide/operations/nightly-refresh.md"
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
    "catalog_shadow_cache_miss_limit",
}
_LOOK_UP = (
    "Look up the cause, repair it, and run the command again "
    f"(see {_PAGE}#if-it-cant-be-taken-out)"
)
_BUILD = (
    "If this change is right, build a new index "
    f"(see {_PAGE}#when-the-index-must-be-built-again)"
)


def next_step(result):
    """Return what to do about the limit in this result.

    The texts are fixed, because every account of the host can read them.
    """
    code = result.get("error_code", result.get("reason"))
    if code in ACCEPTABLE:
        return {"next_step": _ACCEPT}
    if code == "k3s_visibility_blocked":
        return {"next_step": _LOOK_UP}
    return {"next_step": _BUILD} if code in _NEEDS_NEW_INDEX else {}


def review(
    diff,
    max_missing,
    max_changed,
    *,
    explicit_profiles=False,
    waived=frozenset(),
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
