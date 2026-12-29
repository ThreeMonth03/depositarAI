"""Prepare a shared catalog and a fresh model for each file question."""

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from tests.api.conversation.fixtures.quotes import (
    BATS,
    PONDS,
    SAMPLING,
    SAMPLING_CHOICE,
    TRAILS,
    WELLS,
    entry,
)
from tests.api.conversation.fixtures.quotes import settings as settings
from tests.api.conversation.fixtures.records import about_dataset
from tests.support.dataset_fixtures import ConversationFixture, in_memory


@pytest.fixture
def ask(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()

    def turn(
        query: str,
        choice: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        kind: str = "record_question",
        record: int | None = 1,
        status: str = "needs_file_contents",
        cited: Sequence[str] = (),
        datasets: Sequence[str] = (PONDS, BATS, TRAILS),
    ):
        backend.calls.clear()
        backend.plan = about_dataset(query, record, kind)
        backend.catalog_answer["status"] = status
        backend.catalog_answer["citations"] = [
            {"resource": 1, "fields": list(cited)}
        ][: len(cited)]
        backend.file_quotes = choice
        request = TurnRequest(
            query=query,
            state={
                "topic": "調查",
                "time": {"start": turn.year, "end": turn.year}
                if turn.year
                else None,
            },
            previous_dataset_ids=list(datasets),
        )
        engine = turn.engine or ConversationEngine(turn.settings, backend)
        return asyncio.run(engine.turn(request, "test", session=turn.session))

    turn.settings = settings
    turn.year = None
    turn.engine = turn.session = None

    turn.backend = backend
    return turn


@pytest.fixture
def ask_with(
    ask: Callable[..., TurnResponse], monkeypatch: pytest.MonkeyPatch
):
    """Ask with a stand-in for the reranker.

    The default question shares no word with the text, so the shared words
    choose the beginning of the file.
    """
    monkeypatch.setattr(
        "depositarai.api.retrieval.rerank.RERANK_BUSY_PAUSES_S", ()
    )
    call = ask.backend.call
    ask.settings = dataclasses.replace(ask.settings, rerank_enabled=True)

    def turn(
        rank: Callable[[dict[str, Any]], dict[str, Any] | Awaitable[Any]],
        *,
        question: str = SAMPLING,
        choice: Callable[[dict[str, Any]], dict[str, Any]] = SAMPLING_CHOICE,
        datasets: Sequence[str] = (WELLS,),
        record: int | None = 1,
    ):
        async def ranked(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            reply = await call(operation, payload, timeout)
            if operation != "rerank":
                return reply
            reply = rank(payload)
            return await reply if asyncio.iscoroutine(reply) else reply

        monkeypatch.setattr(ask.backend, "call", ranked)
        reply = ask(question, choice, datasets=datasets, record=record)
        operation, payload, _ = ask.backend.calls[-1]
        assert operation == file_quotes.OPERATION
        return reply, [row["text"] for row in payload["passages"]]

    return turn


@pytest.fixture
def reports(monkeypatch: pytest.MonkeyPatch):
    files = []
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: {PONDS: files})

    def add(text: str):
        row = entry("dataset-1", 1, "調查.pdf", "PDF", text)
        files.append((row["context"], text))

    return add
