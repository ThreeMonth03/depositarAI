"""Check validation and delivery of a rewritten message."""

import asyncio
import json
from dataclasses import replace
from typing import ClassVar

import pytest

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import MessagePiece, Piece
from depositarai.api.conversation.message import MessageReading
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.support.dataset_fixtures import ConversationFixture, in_memory


def test_read_uses_the_message_it_receives(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = rewriting(lambda _: TurnRequest(query="只要 CSV"))
    original = TurnRequest(query="氣候", locale="en")
    asyncio.run(engine.turn(original, "test"))
    backend = engine.backend
    assert original.query == "氣候"
    assert backend.calls[0][1]["literal_query"] == "只要 CSV"
    assert backend.opinion_calls[0][1]["message"] == "只要 CSV"
    assert json.loads(backend.calls[1][1]["message"])["message"] == "只要 CSV"
    received = []

    class Judge(Piece):
        Input = MessageReading
        Output: ClassVar = {"reply": TurnResponse}

        async def run(self, turn, value):
            assert turn.locale == "en"
            assert turn.request.locale == "en"
            assert turn.request.query == "只要 CSV"
            received.append(value)
            return "reply", turn.answer(
                "Open", agent="hours", zh="營業時間", en="Hours"
            )

    step = engine.extensions.steps["judge"]
    engine.extensions.steps["judge"] = step._replace(
        piece=Judge(), targets={"reply": "end"}
    )
    asyncio.run(engine.turn(original, "test"))
    assert received[0].edits_only
    assert received[0].condition_mentions[0].field == "formats"


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        (
            {"query": "WQ-7 " * 200},
            "invalid TurnRequest.query: use 1 to 512 characters",
        ),
        ({"query": ""}, "invalid TurnRequest.query: use 1 to 512 characters"),
        (
            {"query": "🌊"},
            "invalid TurnRequest.query: "
            "use words or numbers, without control characters",
        ),
        ({"top_k": 0, "private": 1}, "invalid TurnRequest.top_k"),
        ({"scope_override": None}, "invalid TurnRequest.scope_override"),
        ({"earlier_topics": ""}, "invalid TurnRequest.earlier_topics"),
    ],
)
def test_the_log_blames_the_step_that_made_a_wrong_question(
    monkeypatch, caplog, change, failure
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = rewriting(lambda value: value.model_copy(update=change))
    reply = asyncio.run(engine.turn(TurnRequest(query="WQ-7"), "test"))
    assert reply.status == "unavailable"
    assert not engine.backend.calls
    line = json.loads(caplog.messages[-1])
    assert (line["step"], line["failure"]) == ("rewrite", failure)


def test_a_new_question_is_cleaned_like_a_typed_one(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = rewriting(
        lambda value: value.model_copy(update={"query": " ＣＳＶ\n data "})
    )
    asyncio.run(engine.turn(TurnRequest(query="WQ-7"), "test"))
    assert engine.backend.calls[0][1]["literal_query"] == "CSV data"


def test_a_new_question_reaches_each_step_of_a_literal_search(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    engine = rewriting(
        lambda value: value.model_copy(update={"query": "water quality"}),
        settings,
    )
    seen = []
    search = engine.extensions.steps["search"].piece
    original = search.run

    async def run(turn, value):
        seen.append((turn.request.query, value.state.topic))
        return await original(turn, value)

    monkeypatch.setattr(search, "run", run)
    reply = asyncio.run(engine.turn(TurnRequest(query="WQ-7"), "test"))
    assert reply.status == "ok"
    assert seen == [("water quality", "water quality")]


def rewriting(change, settings=SETTINGS):
    """Put a step before all others that changes the message."""
    engine = ConversationEngine(settings, ConversationFixture())
    first = "topic" if settings.literal_search else "read"
    step = engine.extensions.steps[first]

    class Rewrite(MessagePiece):
        Input = TurnRequest
        Output: ClassVar = {"message": TurnRequest}

        async def run(self, turn, value):
            return "message", change(value)

    engine.extensions.steps[first] = step._replace(entries=())
    engine.extensions.steps["rewrite"] = step._replace(
        piece=Rewrite(), targets={"message": first}
    )
    return engine
