"""Query-time condition states and index filters over projected metadata.

predicates.py projects the indexed fields and belongs to the catalog data
recipe: changing any of its bytes requires a new catalog. The time rule and
the entry points that apply it therefore live here, so a query-time rule
can change without one. predicates.py keeps its own classify_parts,
classify and compile_filters, whose time rule may be older; product code
uses these instead. The other helpers stay there until that recipe next
changes.
"""

from search.catalog.policy import CATALOG_FIELDS
from search.planning.predicates import (
    _bbox_filters,
    _bbox_state,
    _catalog_filters,
    _catalog_state,
    _comparison,
    _extension_terms,
    _format_terms,
    _group_filters,
    _group_state,
    _logic,
    _query_years,
    combine,
    extension_state,
    format_state,
    validate_conditions,
)


def _time_filters(low, high):
    c, logic = _comparison, _logic
    # A known endpoint whose whole precision interval lies in the query
    # proves overlap, whatever the other endpoint is.
    endpoints = (
        logic(
            "AND",
            c("time_status", "in", ["complete", "partial"]),
            c(side + "_known", "==", True),
            c(side + "_lo", ">=", low),
            c(side + "_hi", "<=", high),
        )
        for side in ("start", "end")
    )
    match = logic(
        "OR",
        logic(
            "AND",
            c("time_status", "==", "complete"),
            c("start_hi", "<=", high),
            c("end_lo", ">=", low),
        ),
        *endpoints,
    )
    outside = logic(
        "AND",
        c("time_status", "in", ["complete", "partial"]),
        # No out-of-coverage file year inside the query's years.
        c(
            "file_years_outside_coverage",
            "not between",
            list(_query_years(low, high)),
        ),
        logic(
            "OR",
            logic(
                "AND", c("start_known", "==", True), c("start_lo", ">", high)
            ),
            logic("AND", c("end_known", "==", True), c("end_hi", "<", low)),
        ),
    )
    return [match], [outside]


def _endpoint_inside(meta, low, high):
    """Whether a known endpoint's whole precision interval is in the query.

    The coverage includes that endpoint, so it overlaps the query even when
    the other endpoint is missing.
    """
    return any(
        meta[side + "_known"]
        and low <= meta[side + "_lo"]
        and meta[side + "_hi"] <= high
        for side in ("start", "end")
    )


def _time_state(meta, low, high):
    if meta["time_status"] not in ("complete", "partial"):
        return "unknown"
    if (meta["start_known"] and meta["start_lo"] > high) or (
        meta["end_known"] and meta["end_hi"] < low
    ):
        # A file-name year in the query withholds the mismatch; file-name
        # years never create a match.
        first, last = _query_years(low, high)
        years = meta["file_years_outside_coverage"]
        if any(first <= year <= last for year in years):
            return "unknown"
        return "outside"
    if (
        meta["time_status"] == "complete"
        and meta["start_hi"] <= high
        and meta["end_lo"] >= low
    ) or _endpoint_inside(meta, low, high):
        return "match"
    return "unknown"


def compile_filters(conditions):
    """Produce disjoint match/outside filters; unknown is their complement."""
    query = validate_conditions(conditions)
    parts = []
    if "time" in query:
        parts.append(_time_filters(*query["time"]))
    if "bbox" in query:
        parts.append(_bbox_filters(query["bbox"]))
    if "formats" in query:
        parts.append(_group_filters(_format_terms, *query["formats"]))
    if "extensions" in query:
        parts.append(_group_filters(_extension_terms, *query["extensions"]))
    parts.extend(
        _catalog_filters(field, *query[field][1:])
        for field in CATALOG_FIELDS
        if field in query
    )
    matches = [node for match, _ in parts for node in match]
    exclusions = [node for _, outside in parts for node in outside]
    c, logic = _comparison, _logic
    return {
        "match": logic("AND", *matches)
        if matches
        else c("record", "==", True),
        "outside": logic("OR", *exclusions)
        if exclusions
        else c("record", "==", False),
    }


def classify_parts(meta, conditions):
    """Per-condition states: imperative, independent of the filter AST."""
    query = validate_conditions(conditions)
    parts = {}
    if "time" in query:
        parts["time"] = _time_state(meta, *query["time"])
    if "bbox" in query:
        parts["bbox"] = _bbox_state(meta, query["bbox"])
    if "formats" in query:
        parts["formats"] = _group_state(
            lambda name: format_state(meta, name), *query["formats"]
        )
    if "extensions" in query:
        parts["extensions"] = _group_state(
            lambda value: extension_state(meta, value), *query["extensions"]
        )
    parts.update(
        (field, _catalog_state(meta.get(field, ()), *query[field][1:]))
        for field in CATALOG_FIELDS
        if field in query
    )
    return parts


def classify(meta, conditions):
    """Reference dataset state for all conditions combined."""
    return combine(classify_parts(meta, conditions).values())
