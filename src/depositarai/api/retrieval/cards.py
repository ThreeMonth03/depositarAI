"""Select and label the displayed cards from the verified ranking."""

from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.api.shared.stages import current_trace
from depositarai.catalog.search_terms import column_terms
from depositarai.conditions.predicates import time_relation
from depositarai.conditions.query import is_map_area

from .candidates import SearchHints
from .facets import FacetLabels
from .metadata import separate_copies
from .pins import pin_first
from .ranking import ordered_rows
from .results import ValidatedSearch, add_card_facts
from .search_run import SearchRun


def _keep_map_candidates(
    rows: Sequence[Mapping[str, Any]],
    parts: Mapping[str, Mapping[str, str]],
    limit: int,
    reserved: frozenset[str] | set[str] = frozenset(),
):
    """Make room for both map result groups within the returned-card limit."""
    selected = _reserve_ids(rows, reserved, limit)
    if limit < 2 or len(selected) < limit:
        return selected
    first = parts[selected[0]["dataset_id"]]["place"]
    other = next(
        (row for row in rows if parts[row["dataset_id"]]["place"] != first),
        None,
    )
    if other is not None and other not in selected:
        for index in reversed(range(len(selected))):
            if selected[index]["dataset_id"] not in reserved:
                kept = {row["dataset_id"] for row in selected}
                kept.remove(selected[index]["dataset_id"])
                kept.add(other["dataset_id"])
                return [row for row in rows if row["dataset_id"] in kept]
    return selected


def _distinct_first(
    rows: Sequence[Mapping[str, Any]], result: Mapping[str, Any]
):
    """Defer copies only within their relevance and condition group."""
    relevant = result.get("_relevant", set())
    states = result.get("_condition_states", {})
    parts = result.get("_condition_parts", {})
    groups: dict[tuple[bool, str, str], list[int]] = {}
    for index, row in enumerate(rows):
        key = row["dataset_id"]
        group = (
            key in relevant,
            states.get(key, ""),
            parts.get(key, {}).get("place", ""),
        )
        groups.setdefault(group, []).append(index)

    ordered = list(rows)
    for indices in groups.values():
        first, copies = separate_copies(
            ((i, rows[i].get("presentation")) for i in indices), set()
        )
        for slot, index in zip(indices, first + copies, strict=True):
            ordered[slot] = rows[index]
    return ordered


def _reserve_ids(
    rows: Sequence[Mapping[str, Any]],
    ids: set[str] | frozenset[str],
    limit: int,
):
    """Keep the highest ranked verified IDs and fill the other places."""
    if not ids:
        return rows[:limit]
    available = max(0, limit - len(ids))
    selected = []
    for row in rows:
        if row["dataset_id"] in ids:
            selected.append(row)
        elif available:
            selected.append(row)
            available -= 1
    return selected[:limit]


def _rank(rows: Sequence[Mapping[str, Any]], target: str):
    return next(
        (i for i, row in enumerate(rows, 1) if row["dataset_id"] == target),
        None,
    )


def _explain_cuts(
    ranked: Sequence[Mapping[str, Any]],
    pool: Sequence[Mapping[str, Any]],
    limit: int,
):
    """Tell explain-search where its dataset stood before each cut."""
    trace = current_trace.get()
    explanation = trace.explanation if trace else None
    if explanation is not None:
        explanation.pool_limit = limit
        explanation.pool_rank = _rank(ranked, explanation.dataset_id)
        explanation.card_rank = _rank(pool, explanation.dataset_id)


def _count_pool(rows: Sequence[Mapping[str, Any]], result: dict[str, Any]):
    result["candidate_count"] = len(rows)
    states = result.get("_condition_states")
    counts = result["condition_counts"]
    for row in rows:
        status = "not_checked"
        if states is not None:
            status = states[row["dataset_id"]]
        counts[status] += 1
    if counts["unknown"]:
        # First, as when conditions were counted before ranking.
        result["warnings"].insert(0, "unknown_condition_results_retained")


def render_cards(
    run: SearchRun,
    found: ValidatedSearch,
    limit: int,
    hints: SearchHints,
    facets: FacetLabels,
):
    """Count the pool up to limit before returning the top_k cards."""
    request, result = run.request, run.result
    reserved = pin_first(
        request, result, found.rows, hints.literal_query, hints.exact_ids
    )
    rows = _distinct_first(ordered_rows(found.rows, result), result)
    map_area = is_map_area(request.conditions.place)
    if map_area:
        page = _keep_map_candidates(
            rows, result["_condition_parts"], request.top_k, reserved
        )
        pool = page
    else:
        pool = _reserve_ids(rows, reserved, limit)
        page = _reserve_ids(pool, reserved, request.top_k)
    # A map search has no pool of its own, only the cut of the page.
    _explain_cuts(rows, rows if map_area else pool, limit)
    _count_pool(pool, result)
    if hints.literal_query is None:
        result.pop("_pinned_first", None)
    relevant = result.get("_relevant")
    if relevant is not None:
        shown = {row["dataset_id"] for row in page}
        result["relevant_count"] = len(relevant & shown)
        if map_area and request.top_k < limit:
            # Count against the full strong set before the map exchange.
            result["more_relevant"] = bool(relevant - shown)

    _label_cards(
        result,
        ValidatedSearch(tuple(page), found.query_sha256),
        facets,
        column_terms(hints.literal_query or request.query),
    )


def _label_cards(
    result: dict[str, Any],
    found: ValidatedSearch,
    facets: FacetLabels,
    terms: set[str],
):
    """Attach condition labels, scores and facets in final card order."""
    states = result.get("_condition_states", {})
    parts = result.get("_condition_parts", {})
    result["cards"] = found.cards()
    metadata = facets.metadata or {}
    time = (result["applied_conditions"] or {}).get("time")
    asked = {side: time[side] for side in ("start", "end")} if time else None
    for card, row in zip(result["cards"], found.rows, strict=True):
        identifier = card["dataset_id"]
        if organization := row["organization_id"]:
            card["organization_id"] = organization
        card["condition_status"] = states.get(identifier, "not_checked")
        card["condition_parts"] = parts.get(identifier, {})
        add_card_facts(card, row, metadata.get(identifier, {}))
        for resource in card["resource_context"]:
            _match_columns(resource, terms)
        if (
            asked
            and card["condition_parts"].get("time") == "match"
            and (relation := time_relation(card["temporal_coverage"], asked))
        ):
            card["time_relation"] = relation
    scores = result.get("_scores")
    if scores is not None:
        result["rerank_scores"] = [
            scores[card["dataset_id"]] for card in result["cards"]
        ]
    facets.add_facets(result)


def _match_columns(resource: dict[str, Any], terms: set[str]):
    """Keep the best matching headers in their original order in this CSV."""
    if resource["format"] != "CSV":
        return
    hits = [
        (index, len(terms & column_terms(column)))
        for index, column in enumerate(resource["columns"])
    ]
    matches = [index for index, score in hits if score]
    if matches:
        matches.sort(key=lambda index: hits[index][1], reverse=True)
        resource["matching_columns"] = sorted(matches[:3])
