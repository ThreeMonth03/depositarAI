"""Catalog refresh limits and sync outcomes shared by both operators."""

DEFAULT_MAX_MISSING = 20
DEFAULT_MAX_CHANGED = 200
MAX_LIMIT = 100_000


def valid_limit(value):
    return type(value) is int and 0 <= value <= MAX_LIMIT


def review(diff, max_missing, max_changed, *, explicit_profiles=False):
    """Decide what a sync diff against the routed bundle allows.

    Missing datasets come first: a source outage that hides datasets must
    not withdraw them from search. Sync's own anomaly for a doubled count
    always pauses.

    With automatic carry-forward, profile losses are part of the document
    diff and count toward the same limit as other changes. Explicit profile
    selections still pause for review when they alter existing context.

    :return: ``(status, reason, counts)``; ``status`` is ``changed``,
        ``unchanged`` or ``paused`` and ``reason`` names a pause.
    """
    counts = {key: len(diff[key]) for key in ("added", "missing", "changed")}
    if diff["status"] == "no_search_change":
        return "unchanged", None, counts
    checks = (
        (diff["status"] == "review_required", "refresh_baseline_missing"),
        (counts["missing"] <= max_missing, "refresh_missing_limit"),
        (counts["changed"] <= max_changed, "refresh_changed_limit"),
        (
            "dataset_count_more_than_doubled" not in diff["review_reasons"],
            "refresh_count_anomaly",
        ),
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


def skipped(*, failed=False):
    """The result when another product operation holds the lock."""
    return {
        "schema_version": 1,
        "status": "failed" if failed else "skipped",
        "reason": "product_operation_busy",
    }
