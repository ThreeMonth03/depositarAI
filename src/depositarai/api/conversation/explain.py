"""Explain one dataset in a new turn of the serving conversation engine."""

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, cast

from pydantic import Field

from depositarai.api.retrieval.schemas import QueryContext
from depositarai.api.shared import catalog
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
                timezone="Asia/Taipei",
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


def _recall(trace: StageTrace, evidence: DatasetSearchExplanation):
    """Use only branches that contributed to the fused list."""
    best = None
    for branch, forms in trace.recall.items():
        if branch == "vector" and not evidence.vector_used:
            continue
        for form in forms.values():
            rank = first_dataset_rank(form["candidates"], evidence.dataset_id)
            if rank is not None and (best is None or rank < best):
                best = rank
    if evidence.exact:
        return {"reason": "exact", "limit": evidence.recall_limit}
    if best is not None:
        return {
            "reason": "candidate",
            "rank": best,
            "limit": evidence.recall_limit,
        }
    # Without the vectors, a missing hit says nothing about the dataset.
    reason = "no_hit" if evidence.vector_used else "vector_failed"
    return {"reason": reason, "limit": evidence.recall_limit}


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


def _loss(
    trace: StageTrace,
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
    if reply.state.browse:
        return {"reason": "newest", "limit": limit}
    if evidence.version_excluded:
        return {"reason": "version"}
    if evidence.pool_rank is None:
        return _recall(trace, evidence)
    if evidence.card_rank is None:
        return {
            "reason": "ranking",
            "rank": evidence.pool_rank,
            "limit": evidence.pool_limit,
        }
    return {"reason": "page", "rank": evidence.card_rank, "limit": limit}


async def explain(
    engine: ConversationEngine, payload: ExplainRequest, request_id: str
):
    """Return only fixed outcomes, positions and limits from one fresh turn."""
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
        report = page or _loss(trace, reply, evidence, request.top_k)
        if reply.status == "degraded":
            report["plain"] = True
        elif reply.search and reply.search.rerank_status == "fallback":
            report["fallback"] = True
        return report
