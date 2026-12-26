"""Explain one dataset's place in a new search using the API settings."""

import argparse
import asyncio
import json
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, cast

from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.schemas import Card, QueryContext
from depositarai.api.shared import catalog
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import (
    DatasetSearchExplanation,
    StageTrace,
    capture_stages,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import CatalogError
from depositarai.catalog.presentation import public_key
from depositarai.website_backend.trace import utc_now
from depositarai.website_backend.turn import as_shown
from depositarai.website_backend.user_turn import UserTurn


def _resolve(settings: Settings, name: str) -> list[str]:
    keys = cast(
        Mapping[str, tuple[str, str] | None], catalog.public_keys(settings)
    )
    key = public_key(name)
    if key in keys:
        match = keys[key]
        return [match[0]] if match else []
    return [
        row["dataset_id"]
        for row in cast(
            CatalogBundle, catalog.sealed_bundle(settings)
        ).documents
        if row["title"] == name
    ]


def _place(
    rows: Sequence[Mapping[str, Any]], target: str
) -> tuple[int | None, float | None]:
    for rank, row in enumerate(rows, 1):
        if row["dataset_id"] == target:
            return rank, row.get("score")
    return None, None


def _recall(
    trace: StageTrace, explanation: DatasetSearchExplanation
) -> Iterator[dict[str, str | int | None]]:
    for form, text in enumerate(explanation.terms):
        ranks: dict[str, str | int | None] = {}
        for branch, forms in trace.recall.items():
            if branch == "vector" and not explanation.vector_used:
                ranks[branch] = "unused"
            elif form in forms:
                ranks[branch] = _place(
                    forms[form]["candidates"], explanation.dataset_id
                )[0]
            else:
                ranks[branch] = "unknown"
        yield {"text": text, **ranks}


def _visibility(card: Card, visible: int | None) -> list[str]:
    if visible is not None and card.rank > visible:
        return ["Weaker match"]
    if card.condition_status == "unknown":
        return ["Unconfirmed conditions"]
    return []


def _page(reply: TurnResponse, target: str) -> tuple[int | None, list[str]]:
    search = reply.search
    if not search:
        return None, []
    seen: set[str] = set()
    visible = search.relevant_count
    if visible is not None:
        visible = max(visible, reply.comparison_visible_count or 0)
    for card in search.cards:
        presentation = cast(Mapping[str, str], card.presentation or {})
        key = presentation.get("duplicate_key")
        if card.dataset_id == target:
            reasons = _visibility(card, visible)
            if key in seen:
                reasons.append("Folded duplicate")
            return card.rank, reasons
        if key:
            seen.add(key)
    return None, []


def _cut(trace: StageTrace, explanation: DatasetSearchExplanation) -> str:
    target = explanation.dataset_id
    if _place(trace.rrf, target)[0] is None:
        recalled = explanation.exact or any(
            isinstance(row[branch], int)
            for row in _recall(trace, explanation)
            for branch in ("bm25", "vector")
        )
        return "Candidate limit" if recalled else "No hit"
    return "Page limit" if explanation.retained else "Ranking limit"


def _losses(
    trace: StageTrace,
    reply: TurnResponse,
    explanation: DatasetSearchExplanation,
) -> list[str]:
    reasons: list[str] = []
    if explanation.withdrawn:
        reasons.append("Withdrawn")
    for field, state in explanation.parts.items():
        if state == "outside":
            reasons.append(f"Excluded by {field}")
    if explanation.version_excluded:
        reasons.append("Excluded version")
    if reply.search is None:
        reasons.append(f"Search {reply.status} ({reply.reason})")
    elif not reasons:
        reasons.append(
            "Outside the newest results"
            if reply.state.browse
            else _cut(trace, explanation)
        )
    return reasons


def _report(
    trace: StageTrace,
    reply: TurnResponse,
    explanation: DatasetSearchExplanation,
):
    target = explanation.dataset_id
    rank, reasons = _page(reply, target)
    if rank is None:
        reasons = _losses(trace, reply, explanation)
    print(" / ".join(reasons) or "Shown")
    print(f"Catalog: {target}, withdrawn={explanation.withdrawn}")
    print("Conditions:", json.dumps(explanation.filters, ensure_ascii=False))
    print("Checks:", json.dumps(explanation.parts))
    for form in _recall(trace, explanation):
        print(json.dumps(form, ensure_ascii=False))
    fused, _ = _place(trace.rrf, target)
    print(f"Candidate: {fused}, exact={explanation.exact}")
    place, score = _place(trace.rerank, target)
    status = reply.search.rerank_status if reply.search else "not_run"
    if status != "applied":
        place = None
    print(f"Rerank: {status}, rank={place}, score={score}")
    if explanation.ranking_text:
        print(
            "Text:", json.dumps(explanation.ranking_text, ensure_ascii=False)
        )
    print(f"Limit: {explanation.pool_limit}, kept={explanation.retained}")
    print(f"Page: {rank}")


async def _run(settings: Settings, request: TurnRequest, target: str) -> None:
    backend = ConversationBackend(settings=settings)
    engine = ConversationEngine(settings, backend)
    await engine.search.facets.wait_for_preload()
    with capture_stages(True) as trace:
        assert trace is not None
        explanation = DatasetSearchExplanation(target)
        trace.explanation = explanation
        explanation.withdrawn = target in cast(
            frozenset[str], catalog.withdrawals(settings).ids
        )
        reply = await engine.turn(request, "explain-search")
        _report(trace, as_shown(reply), explanation)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("dataset", help="name, ID or exact title")
    parser.add_argument("--top-k", type=int, default=5)
    try:
        args = parser.parse_args(argv)
        user = UserTurn(query=args.question, top_k=args.top_k, version=0)
        request = TurnRequest(
            query=user.query,
            top_k=user.top_k,
            context=QueryContext(
                reference_time=utc_now(), timezone=user.timezone
            ),
        )
        settings = Settings.from_environment()
        matches = _resolve(settings, args.dataset)
        if len(matches) > 1:
            print("Ambiguous name. Use the ID.")
            return 2
        if matches:
            asyncio.run(_run(settings, request, matches[0]))
        else:
            print("Missing from catalog")
    except (CatalogError, OSError, ValueError, RuntimeError, KeyError):
        print("Run in a checkout with the search API settings and files.")
        return 1
    return 0
