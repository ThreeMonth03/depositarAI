"""Select and label the displayed cards from the verified ranking."""

from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.api.shared.search_terms import search_terms
from depositarai.api.shared.stages import current_trace
from depositarai.conditions.predicates import time_relation
from depositarai.conditions.query import is_map_area

from .candidates import SearchHints
from .facets import FacetLabels
from .pins import pin_first
from .ranking import ordered_rows
from .results import ValidatedSearch, add_card_facts
from .search_run import SearchRun


def _keep_map_candidates(
    rows: Sequence[Mapping[str, Any]],
    parts: Mapping[str, Mapping[str, str]],
    limit: int,
):
    """Make room for both map result groups within the returned-card limit."""
    selected = rows[:limit]
    if limit < 2 or len(selected) < limit:
        return selected
    first = parts[selected[0]["dataset_id"]]["place"]
    other = next(
        (row for row in rows if parts[row["dataset_id"]]["place"] != first),
        None,
    )
    if other is not None and other not in selected:
        return (*selected[:-1], other)
    return selected


def render_cards(
    run: SearchRun,
    found: ValidatedSearch,
    limit: int,
    hints: SearchHints,
    facets: FacetLabels,
):
    """Count the pool up to limit before returning the top_k cards."""
    request, result = run.request, run.result
    pin_first(
        request, result, found.rows, hints.literal_query, hints.exact_ids
    )

    # Place and pin promotions can change which candidates make the cut.
    # Other tie breaks apply only within the retained set.
    rows: Sequence[Mapping[str, Any]] = found.rows
    promote = request.conditions.place or result.get("_pinned_first")
    if promote:
        rows = ordered_rows(rows, result)
    if is_map_area(request.conditions.place):
        rows = _keep_map_candidates(
            rows, result["_condition_parts"], request.top_k
        )
    rows = rows[:limit]
    trace = current_trace.get()
    explanation = trace.explanation if trace else None
    if explanation is not None:
        explanation.pool_limit = limit
        explanation.retained = any(
            row["dataset_id"] == explanation.dataset_id for row in rows
        )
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

    if not promote:
        rows = ordered_rows(rows, result)
    # The caller's top_k limits the cards, after counting the retained pool.
    rows = rows[: request.top_k]
    if hints.literal_query is None:
        result.pop("_pinned_first", None)
    relevant = result.get("_relevant")
    if relevant is not None:
        result["relevant_count"] = sum(
            row["dataset_id"] in relevant for row in rows
        )

    _label_cards(
        result,
        ValidatedSearch(tuple(rows), found.query_sha256),
        facets,
        search_terms(hints.literal_query or request.query),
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
        (index, len(terms & search_terms(column)))
        for index, column in enumerate(resource["columns"])
    ]
    matches = [index for index, score in hits if score]
    if matches:
        matches.sort(key=lambda index: hits[index][1], reverse=True)
        resource["matching_columns"] = sorted(matches[:3])
