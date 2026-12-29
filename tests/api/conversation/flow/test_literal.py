"""Check literal searches, repeated results and admission when busy."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
import yaml

from depositarai.api.conversation import references
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.message import JudgeMessage
from depositarai.api.conversation.overview.reply import OverviewEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import FairQueue
from depositarai.api.shared.catalog import CatalogLookups
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    in_memory,
    report,
)
from tests.support.site_flow import site_engine

from .fixtures import rows


def test_literal_search_pins_public_identifiers(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    index = {
        IDS[0]: (IDS[0], "uuid"),
        "https://example.org/dataset/river-water": (IDS[1], "slug"),
        "water": (IDS[1], "slug"),
    }
    monkeypatch.setattr(
        references, "lookups", lambda _: CatalogLookups(index, {})
    )
    monkeypatch.setattr(
        references, "withdrawals", lambda _: SimpleNamespace(ids=set())
    )
    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    backend = ConversationFixture()
    engine = ConversationEngine(settings, backend)
    for query, expected in (
        (IDS[0], [IDS[0]]),
        ("https://example.org/dataset/river-water", [IDS[1]]),
        ("water", None),
    ):
        reply = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
        assert reply.status == "ok"
        operation, payload, _ = backend.calls.pop()
        assert operation == "retrieve"
        assert payload.get("exact_ids") == expected
        words = reply.model_dump()["search_words"]
        assert words["your_words"] == payload["query"]
        assert not words["translation_unavailable"]
    assert not backend.calls and not backend.opinion_calls


def test_literal_repeat_keeps_the_cards_already_shown(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    backend = ConversationFixture()
    backend.retrieval = report("water", count=2)
    engine = ConversationEngine(settings, backend)
    first = asyncio.run(
        engine.turn(TurnRequest(query="water", top_k=2), "test")
    )
    assert first.search is not None
    shown = [card.dataset_id for card in first.search.cards]
    # The next recall starts with a different dataset.
    found = report("water", count=len(shown) + 1)
    first_row, second_row, _ = found["results"]
    first_row["rank_fusion_score"] = 0.5
    second_row["rank_fusion_score"] = 1.0
    found["results"][:2] = [second_row, first_row]
    backend.retrieval = found
    repeat = ConditionEditRequest(
        state=first.state,
        edit={"op": "repeat"},
        previous_dataset_ids=shown,
        top_k=len(shown) + 1,
    )
    reply = asyncio.run(engine.turn(repeat, "test"))
    assert reply.search is not None
    assert [card.dataset_id for card in reply.search.cards] == [
        *shown,
        IDS[len(shown)],
    ]


def test_literal_search_has_no_summary_or_overflow_to_the_judge():
    from depositarai.api.shared.admission import Busy, FairQueue

    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    backend = ConversationFixture()
    slots = FairQueue(waiting=0)
    engine = ConversationEngine(settings, backend, slots=slots)
    assert list(engine.extensions.steps) == [
        "topic",
        "edit",
        "search",
    ]
    assert not engine.extensions.summary

    async def ask():
        async with slots.claim("holder"):
            with pytest.raises(Busy):
                await engine.turn(TurnRequest(query="water"), "test", "guest")
        overview = OverviewEngine(settings, backend)
        request = OverviewRequest(
            query="water",
            dataset_ids=[IDS[0]],
            catalog_manifest_sha256="b" * 64,
        )
        assert (await overview.overview(request, "test")).status == "none"

    asyncio.run(ask())
    assert not backend.calls and not backend.opinion_calls


class DoubleJudge(JudgeMessage):
    async def run(self, turn, value):
        result = await super().run(turn, value)
        await turn.call("scope", {}, 1)
        return result


def test_a_site_judge_cannot_call_the_subject_model_twice(tmp_path):
    from depositarai.api.shared.admission import Busy

    plan = rows()
    judge = next(row for row in plan if row.get("id") == "judge")
    judge["class"] = f"{__name__}.DoubleJudge"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    engine = site_engine(tmp_path)

    async def ask():
        async with engine.slots.claim("a"):
            with pytest.raises(Busy) as caught:
                await engine.turn(TurnRequest(query="氣候"), "test", "a")
            assert caught.value.charged

    asyncio.run(ask())
    assert [op for op, *_ in engine.backend.calls] == ["scope"]


def test_a_full_queue_without_a_subject_model_returns_busy(monkeypatch):
    from depositarai.api.shared.admission import Busy

    monkeypatch.setenv("SEARCH_API_SCOPE_USE", "answer")
    backend = ConversationFixture()
    slots = FairQueue(waiting=0)
    engine = ConversationEngine(SETTINGS, backend, slots=slots)

    async def ask():
        async with slots.claim("holder"):
            with pytest.raises(Busy):
                await engine.turn(TurnRequest(query="water"), "test", "guest")

    asyncio.run(ask())
    assert not backend.calls and not backend.opinion_calls
