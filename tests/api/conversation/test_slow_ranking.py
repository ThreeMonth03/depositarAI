"""A slow ranking leaves time for the reply, on a simulated clock."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from depositarai.api.conversation.agents.load import load
from depositarai.api.conversation.agents.use_tool import use_tool
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.agent_settings import checked_settings
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval import engine as retrieval
from depositarai.api.shared.config import Settings
from tests.support.dataset_fixtures import ConversationFixture

SETTINGS = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"), True)


class SimulatedLoop(asyncio.SelectorEventLoop):
    """Jump to the next timer instead of waiting for it."""

    def __init__(self):
        super().__init__()
        self.now = 0.0
        select = self._selector.select

        def jump(timeout=None):
            assert timeout is not None, "nothing left to wait for"
            self.now += timeout
            return select(0)

        self._selector.select = jump

    def time(self):
        return self.now

    def run_in_executor(self, _executor, call, *arguments):
        """Run it at once, because a thread would need real time."""
        done = self.create_future()
        done.set_result(call(*arguments))
        return done


class SlowBackend(ConversationFixture):
    def __init__(self, **seconds):
        super().__init__()
        self.seconds = seconds

    async def call(self, operation, payload, timeout):
        await asyncio.sleep(self.seconds.get(operation, 0))
        return await super().call(operation, payload, timeout)


@pytest.fixture
def simulate(monkeypatch):
    """Return a function that runs a coroutine, and says how long it took."""

    def run(coroutine):
        with asyncio.Runner(loop_factory=SimulatedLoop) as runner:
            loop = runner.get_loop()
            monkeypatch.setattr("time.monotonic", loop.time)
            return runner.run(coroutine), loop.time()

    return run


@pytest.mark.parametrize(
    ("ranking", "status", "warnings", "seconds"),
    [(39, "applied", [], 114), (46, "fallback", ["rerank_timeout"], 115)],
)
def test_a_slow_ranking_leaves_the_results(
    monkeypatch, simulate, ranking, status, warnings, seconds
):
    monkeypatch.setattr(retrieval, "REQUEST_DEADLINE_S", 60)
    monkeypatch.setattr(retrieval, "AFTER_RANKING_S", 5)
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
    monkeypatch, simulate, limit, reserve, found, seconds
):
    monkeypatch.setattr(retrieval, "REQUEST_DEADLINE_S", limit)
    monkeypatch.setattr(retrieval, "AFTER_RANKING_S", reserve)
    backend = SlowBackend(retrieve=found, rerank=60)

    async def search():
        turn = SimpleNamespace(
            retrieval=retrieval.RetrievalEngine(backend, SETTINGS),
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
