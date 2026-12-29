"""Check how the reranker chooses passages and shares the deadline."""

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.context import TURN_DEADLINE_S
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.shared.backend_contract import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
)
from depositarai.api.shared.config import Settings
from depositarai.reranker.contract import rank_scores
from tests.api.conversation.fixtures.quotes import (
    SAMPLING,
    WELLS,
    fails,
    operations,
    shown,
)
from tests.support.dataset_fixtures import in_memory


def finds_the_sampling(payload: dict[str, Any]):
    """Stand in for a reranker that reads both languages."""
    return rank_scores(
        [float("貝勒管" in passage) for passage in payload["passages"]]
    )


def by_shared_words(settings: Settings):
    return [quote.text for quote in shown(settings, SAMPLING, WELLS)]


def test_the_reranker_chooses_the_passages(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
):
    reply, offered = ask_with(finds_the_sampling)
    (quote,) = reply.quotes
    assert "貝勒管" in quote.text
    assert len(offered) == file_quotes.MAX_PASSAGES
    assert quote.text not in by_shared_words(ask.settings)
    # It starts only after the catalog has said that a file may help.
    assert operations(ask.backend)[-3:] == [
        "conversation_catalog_answer",
        "rerank",
        file_quotes.OPERATION,
    ]


@pytest.mark.parametrize(
    "rank",
    [
        fails(BackendBusy),
        fails(BackendTimeout),
        fails(BackendFailure),
        lambda _: {"order": [0]},
    ],
)
def test_without_a_ranking_the_shared_words_choose(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
    rank: Callable[[dict[str, Any]], dict[str, Any] | Awaitable[Any]],
):
    _, offered = ask_with(rank)
    assert "rerank" in operations(ask.backend)
    assert offered == by_shared_words(ask.settings)


def test_a_switched_off_reranker_is_not_called(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
):
    ask.settings = dataclasses.replace(ask.settings, rerank_enabled=False)
    _, offered = ask_with(fails(AssertionError))
    assert "rerank" not in operations(ask.backend)
    assert offered == by_shared_words(ask.settings)


@pytest.mark.parametrize(
    ("turn_seconds", "ranking", "choice"), [(120, 2, 10), (24, 1, 9)]
)
def test_passages_and_choice_share_the_files_deadline(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    turn_seconds: int,
    ranking: int,
    choice: int,
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now)
    monkeypatch.setattr(file_quotes, "time", clock)
    monkeypatch.setattr(
        "depositarai.api.conversation.context.TURN_DEADLINE_S", turn_seconds
    )
    for module in ("context", "engine", "planning"):
        monkeypatch.setattr(
            f"depositarai.api.conversation.{module}.time", clock
        )
    monkeypatch.setattr("depositarai.api.retrieval.rerank.time", clock)
    passages = file_quotes._read

    def read(*args):
        clock.now += 10
        return passages(*args)

    monkeypatch.setattr(file_quotes, "_read", read)
    ask_with(fails(BackendBusy))
    limits = {op: seconds for op, _, seconds in ask.backend.calls}
    assert limits["rerank"] == ranking
    assert limits[file_quotes.OPERATION] == choice


def test_a_slow_reranker_leaves_time_for_the_choice(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
):
    # Six seconds are left for the files, and five of them for the choice.
    monkeypatch.setattr(file_quotes, "REPLY_RESERVE_S", TURN_DEADLINE_S - 6)
    monkeypatch.setattr(file_quotes, "CHOICE_RESERVE_S", 5)
    _, offered = ask_with(lambda _: asyncio.sleep(30))
    assert "rerank" in operations(ask.backend)
    assert offered == by_shared_words(ask.settings)
