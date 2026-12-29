"""Explain one dataset in a new turn of the serving conversation engine."""

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, cast

from pydantic import Field

from depositarai.api.retrieval.schemas import QueryContext
from depositarai.api.shared import catalog
from depositarai.api.shared.catalog_limits import MAX_RETRIEVED
from depositarai.api.shared.config import Settings
from depositarai.api.shared.schemas import StrictModel
from depositarai.api.shared.stages import (
    DatasetSearchExplanation,
    StageTrace,
    capture_stages,
    first_dataset_rank,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.presentation import public_key
from depositarai.catalog.query import MAX_TOP_K
from depositarai.catalog.search_terms import search_terms
from depositarai.site import SITE

from .engine import ConversationEngine
from .wire.turn_replies import TurnResponse, as_shown
from .wire.types import TurnRequest


class ExplainRequest(StrictModel):
    query: str
    dataset: str = Field(min_length=1)
    top_k: int = Field(default=10, ge=1, le=MAX_TOP_K)

    def initial_turn(self):
        return TurnRequest(
            query=self.query,
            top_k=self.top_k,
            context=QueryContext(
                reference_time=datetime.now(timezone.utc).isoformat(),
                timezone=SITE.timezone,
            ),
        )


def _resolve(settings: Settings, name: str) -> list[str] | None:
    keys = cast(
        Mapping[str, tuple[str, str] | None], catalog.public_keys(settings)
    )
    key = public_key(name)
    if key in keys:
        match = keys[key]
        return [match[0]] if match else None
    return [
        row["dataset_id"]
        for row in cast(
            CatalogBundle, catalog.sealed_bundle(settings)
        ).documents
        if row["title"] == name
    ]


def _form(
    trace: StageTrace,
    evidence: DatasetSearchExplanation,
    index: int,
    query: str,
    outcome: str,
):
    ranks: dict[str, int | None] = {}
    entered = False
    for stage, branch in (("bm25", "lexical"), ("vector", "vector")):
        if stage == "vector" and not evidence.vector_used:
            ranks[stage] = None
            continue
        rows = trace.recall[stage].get(index, {}).get("candidates", [])
        rank = first_dataset_rank(rows, evidence.dataset_id)
        entered |= rank is not None
        ranks[stage] = rank or evidence.tail.get((query, branch))
    reason = outcome
    words = search_terms(query)
    matched = words & evidence.words
    if not entered:
        if any(ranks.values()):
            reason = "list_cut"
        elif not evidence.vector_used:
            reason = "vector_failed"
        else:
            reason = "no_hit" if matched else "no_words"
    return {
        "form": ("original", "translation", "synonym")[min(index, 2)],
        "reason": reason,
        "words": sorted(words),
        "matched": sorted(matched),
        **ranks,
    }


def _recall(evidence: DatasetSearchExplanation):
    if evidence.exact:
        reason = "exact"
    elif evidence.fusion_rank is not None:
        reason = "candidate"
    elif evidence.tail and (
        evidence.vector_used or any(b == "lexical" for _, b in evidence.tail)
    ):
        reason = "list_cut"
    else:
        reason = "no_hit" if evidence.vector_used else "vector_failed"
    report: dict[str, Any] = {"reason": reason, "limit": evidence.recall_limit}
    if evidence.fusion_rank is not None:
        report["rank"] = evidence.fusion_rank
    return report


def _page(reply: TurnResponse, target: str, limit: int):
    search = reply.search
    assert search is not None
    seen = set()
    visible = search.relevant_count
    if visible is not None:
        visible = max(visible, reply.comparison_visible_count or 0)
    for card in search.cards:
        key = cast(Mapping[str, str], card.presentation or {}).get(
            "duplicate_key"
        )
        if card.dataset_id == target:
            reason = "shown"
            if key in seen:
                reason = "folded"
            elif visible is not None and card.rank > visible:
                reason = "weaker"
            elif card.condition_status == "unknown":
                reason = "unconfirmed"
            return {"reason": reason, "rank": card.rank, "limit": limit}
        if key:
            seen.add(key)
    return None


def _count_loss(evidence: DatasetSearchExplanation, limit: int):
    if evidence.counted:
        return {"reason": "newest", "limit": limit}
    if evidence.counted is False:
        return {"reason": "unconfirmed"}
    return {"reason": "no_hit"}


def _loss(
    reply: TurnResponse,
    evidence: DatasetSearchExplanation,
    limit: int,
) -> dict[str, Any]:
    if evidence.withdrawn:
        return {"reason": "withdrawn"}
    if reply.search is None:
        return {
            "reason": "no_search",
            "outcome": reply.reason,
            "status": reply.status,
        }
    for field, state in evidence.parts.items():
        if state == "outside":
            return {"reason": "condition", "condition": field}
    if reply.is_catalog_count:
        return _count_loss(evidence, limit)
    if reply.state.browse:
        return {"reason": "newest", "limit": limit}
    if evidence.version_excluded:
        return {"reason": "version"}
    if evidence.pool_rank is None:
        return _recall(evidence)
    if evidence.card_rank is None:
        return {
            "reason": "ranking",
            "rank": evidence.pool_rank,
            "limit": evidence.pool_limit,
        }
    return {"reason": "page", "rank": evidence.card_rank, "limit": limit}


def _describe_forms(
    trace: StageTrace,
    evidence: DatasetSearchExplanation,
    report: dict[str, Any],
):
    forms = [
        _form(trace, evidence, i, query, report["reason"])
        for i, query in enumerate(evidence.terms)
    ]
    reasons = {row["reason"] for row in forms}
    if reasons == {"shown"}:
        return
    if report["reason"] == "no_hit" and reasons == {"no_words"}:
        report["reason"] = "no_words"
    report.update(
        list_limit=MAX_TOP_K,
        checked=MAX_RETRIEVED,
        joined_limit=evidence.recall_limit,
        joined_rank=first_dataset_rank(trace.rrf, evidence.dataset_id),
        forms=forms,
    )


async def explain(
    engine: ConversationEngine, payload: ExplainRequest, request_id: str
):
    """Report the first loss in each form without saving the search."""
    request = payload.initial_turn()
    matches = _resolve(engine.settings, payload.dataset)
    if matches is None or len(matches) > 1:
        return {"reason": "ambiguous"}
    if not matches:
        return {"reason": "missing"}
    target = matches[0]
    if target in catalog.withdrawals(engine.settings).ids:
        return {"reason": "withdrawn"}
    with capture_stages(True) as trace:
        assert trace is not None
        evidence = DatasetSearchExplanation(target)
        trace.explanation = evidence
        reply = await engine.turn(request, request_id, require_slot=True)
        if reply.status == "unavailable":
            return {"reason": "unavailable"}
        page = (
            _page(as_shown(reply), target, request.top_k)
            if reply.search
            else None
        )
        report = page or _loss(reply, evidence, request.top_k)
        if reply.is_catalog_count and reply.search:
            report["outcome"] = reply.reason
        if reply.status == "degraded":
            report["plain"] = True
        elif reply.search and reply.search.rerank_status == "fallback":
            report["fallback"] = True
        if evidence.recall_limit and report["reason"] not in {
            "withdrawn",
            "no_search",
            "condition",
        }:
            _describe_forms(trace, evidence, report)
        return report
