"""Recall eligible candidates and check withdrawals across ranking."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any

from depositarai.api.shared.backend import RETRIEVAL_TIMEOUT_S, observe_stage
from depositarai.api.shared.catalog import withdrawals
from depositarai.api.shared.stages import current_explanation, current_trace
from depositarai.catalog.query import normalize_query
from depositarai.eligibility import EligibilityError

from .languages import alternate_queries
from .results import ValidatedSearch
from .schemas import RetrievalText
from .search_run import RetrievalFailure, SearchRun


@dataclass(frozen=True)
class SearchHints:
    """Evidence from the original wording and exclusions for this search."""

    literal_query: str | None = None
    exact_ids: Sequence[str] | None = None
    exclude_version: Callable[[str], bool] | None = None
    # Card labels use the kept subject before ranking adds search words.
    column_subject: RetrievalText | None = None
    # Before preferred places and extra search words are added for ranking.
    facet_topic: RetrievalText | None = None
    # What the visitor wrote beside the topic. Only recall and the reranker
    # read it, after the query and never after a translation.
    message_words: str = ""


def _without_withdrawn(found: ValidatedSearch, withdrawn: Collection[str]):
    if not withdrawn:
        return found
    explanation = current_explanation()
    if explanation and explanation.dataset_id in withdrawn:
        explanation.withdrawn = True
    return ValidatedSearch(
        tuple(row for row in found.rows if row["dataset_id"] not in withdrawn)
    )


async def request_candidates(
    run: SearchRun,
    conditions: dict[str, Any],
    recall_limit: int,
    hints: SearchHints,
):
    """Exclude withdrawals at recall and again before verifying conditions."""
    request = run.request
    query = f"{request.query} {hints.message_words}".strip()
    payload = {
        "query": normalize_query(query),
        "top_k": recall_limit,
        "conditions": conditions,
        "withdrawn": sorted(withdrawals(run.settings).ids),
    }
    alternates = alternate_queries(request)
    if alternates:
        # Omitted otherwise: a search without them sends what it did.
        payload["alternates"] = alternates
    if hints.exact_ids:
        payload["exact_ids"] = list(hints.exact_ids)
    envelope = await run.call("retrieve", payload, RETRIEVAL_TIMEOUT_S)
    found = ValidatedSearch.from_report(
        query,
        envelope,
        conditions=conditions,
        manifest_sha256=run.settings.manifest_sha256,
        maximum=recall_limit,
    )
    if found.vector_fallback:
        run.result["warnings"].append("vector_recall_unavailable")
    checked = withdrawals(run.settings)
    found = _without_withdrawn(found, checked.ids)
    excludes = hints.exclude_version
    if excludes is None:
        return found
    kept = tuple(row for row in found.rows if not excludes(row["title"]))
    explanation = current_explanation()
    if explanation is not None:
        explanation.version_excluded = any(
            row["dataset_id"] == explanation.dataset_id and row not in kept
            for row in found.rows
        )
    return ValidatedSearch(kept)


def filter_eligible(run: SearchRun, found: ValidatedSearch):
    """Recheck after condition verification and trace the retained IDs."""
    with observe_stage("eligibility"):
        filtered = _without_withdrawn(found, withdrawals(run.settings).ids)
    if (trace := current_trace.get()) is not None:
        trace.checked_conditions(
            [row["dataset_id"] for row in found.rows],
            run.result.get("_condition_states", {}),
            run.result.get("_condition_parts", {}),
            {row["dataset_id"] for row in filtered.rows},
        )
    return filtered, len(filtered.rows) != len(found.rows)


def confirm_eligible(
    run: SearchRun,
    found: ValidatedSearch,
    changed: bool,
):
    """Refuse a stale ranking or a withdrawal that raced with ranking."""
    if changed and run.result["rerank_status"] == "fallback":
        raise EligibilityError("ranking unavailable after withdrawal change")
    withdrawn = withdrawals(run.settings).ids
    for key in withdrawn:
        run.facet_rows.pop(key, None)
    if not withdrawn.isdisjoint(row["dataset_id"] for row in found.rows):
        explanation = current_explanation()
        if explanation is not None:
            explanation.withdrawn = explanation.dataset_id in withdrawn
        raise EligibilityError("withdrawals changed during ranking")


def eligibility_unavailable(result: dict[str, Any]):
    result.update(
        status="unavailable", warnings=[RetrievalFailure.ELIGIBILITY]
    )
    result.pop("rerank_relevance_cutoff", None)
