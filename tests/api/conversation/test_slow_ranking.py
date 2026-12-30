"""A slow ranking leaves time for the reply, on a simulated clock."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.agents.load import load
from depositarai.api.conversation.agents.use_tool import use_tool
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.agent_settings import checked_settings
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval import engine, rerank
from depositarai.api.shared.config import Settings
from tests.support.dataset_fixtures import ConversationFixture
from tests.support.simulated_loop import simulate

SETTINGS = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"), True)


class SlowBackend(ConversationFixture):
    def __init__(self, **seconds):
        super().__init__()
        self.seconds = seconds

    async def call(self, operation, payload, timeout):
        await asyncio.sleep(self.seconds.get(operation, 0))
        return await super().call(operation, payload, timeout)


def test_an_agent_cannot_extend_a_shorter_turn():
    backend = SlowBackend(rerank=6)

    async def search():
        turn = SimpleNamespace(
            retrieval=engine.RetrievalEngine(backend, SETTINGS),
            request_id="test",
            deadline=4,
            timing={},
        )
        return await use_tool(
            turn,
            load(checked_settings({})),
            "catalog_search",
            {"query": "ponds"},
            9000,
        )

    (step, shown), _ = simulate(search())
    assert not step.error
    assert len(shown.items) == 5
    assert "rerank" not in [op for op, *_ in backend.calls]


@pytest.mark.parametrize(
    ("budget", "available", "forms"),
    [
        (8, 19, ("水溫",)),
        (60, 10, ()),
        (60, 11, ("水溫",)),
        (60, 19, ("水溫",)),
    ],
)
def test_file_translation_leaves_time_for_a_choice(
    monkeypatch, budget, available, forms
):
    device = "cpu" if budget == 60 else "cuda:0"
    monkeypatch.setattr(file_quotes, "DEVICE", device)
    monkeypatch.setattr(file_quotes, "REQUEST_DEADLINE_S", budget)
    backend = ConversationFixture()
    backend.translation = {"topic_zh": "水溫"}
    turn = SimpleNamespace(
        session=None,
        deadline=120,
        retrieval=engine.RetrievalEngine(backend, SETTINGS),
        call=backend.call,
    )
    translated, _ = simulate(
        file_quotes._translate(
            turn, "water temperature", available, needed=True
        )
    )
    assert translated == forms
    assert [op for op, *_ in backend.calls] == [
        "conversation_translate"
    ] * len(forms)


@pytest.mark.parametrize(
    ("ranking", "status", "warnings", "seconds"),
    [(39, "applied", [], 114), (46, "fallback", ["rerank_timeout"], 115)],
)
def test_a_slow_ranking_leaves_the_results(
    monkeypatch, ranking, status, warnings, seconds
):
    monkeypatch.setattr(rerank, "REQUEST_DEADLINE_S", 60)
    monkeypatch.setattr(rerank, "AFTER_RANKING_S", 5)
    # Planning and search take 75 of the 120 seconds.
    backend = SlowBackend(conversation_plan=55, retrieve=20, rerank=ranking)

    async def turn():
        return await ConversationEngine(SETTINGS, backend).turn(
            TurnRequest(query="找氣候資料"), "test"
        )

    reply, spent = simulate(turn())
    assert reply.status == "ok"
    assert reply.search.cards
    assert (reply.search.rerank_status, reply.search.warnings) == (
        status,
        warnings,
    )
    assert spent == seconds


@pytest.mark.parametrize(
    ("limit", "reserve", "found", "seconds"),
    [
        pytest.param(8, 0, 18, 24, id="card"),
        pytest.param(60, 5, 2, 19, id="cpu"),
    ],
)
def test_a_slow_ranking_leaves_the_results_to_an_agent(
    monkeypatch, limit, reserve, found, seconds
):
    monkeypatch.setattr(rerank, "REQUEST_DEADLINE_S", limit)
    monkeypatch.setattr(rerank, "AFTER_RANKING_S", reserve)
    backend = SlowBackend(retrieve=found, rerank=60)

    async def search():
        turn = SimpleNamespace(
            retrieval=engine.RetrievalEngine(backend, SETTINGS),
            request_id="test",
            deadline=120,
            timing={},
        )
        given = {"query": "ponds"}
        return await use_tool(
            turn, load(checked_settings({})), "catalog_search", given, 9000
        )

    (step, shown), spent = simulate(search())
    assert not step.error
    assert len(shown.items) == 5
    assert spent == seconds
