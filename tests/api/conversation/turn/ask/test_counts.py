"""Check which search a count applies to."""

import json
from itertools import product

import pytest

from depositarai.api.conversation.catalog_counts import count_scope
from depositarai.api.conversation.message import MessageReading
from depositarai.api.conversation.planning import catalog_kinds
from depositarai.api.conversation.turn.ask import reply_schema
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.reply import Reading, Reply, read_reply
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from tests.api.conversation.fixtures.mentions import CLOCK


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ("how many of these are from Pingtung County?", "10013"),
        ("how many are from Taichung City?", "66000"),
        ("其中有幾筆來自屏東縣？", "10013"),
    ],
)
@pytest.mark.parametrize("shown", [{}, {1: "River discharge"}])
def test_count_place_roles_and_record_choices(query, code, shown):
    state = SearchState.model_validate(
        {
            "topic": "river discharge",
            "time": {"start": "2015", "end": "2015"},
        }
    )
    request = TurnRequest(query=query, state=state)
    mentions = read_mentions(query, CLOCK, "2015")
    (place,) = mentions
    assert place.values == (f"county:{code}",)
    reading = MessageReading(state, mentions, False)
    allowed = catalog_kinds(state, shown)
    schema = reply_schema(state, mentions, shown, allowed=allowed, query=query)
    fields = schema["properties"]
    roles = fields["roles"]["properties"]["1"]["enum"]
    assert set(roles) == {"include", "near", "exclude", "unsure"}
    topics = (None, state.topic, place.text, place.text.split()[0])
    for role, topic, record in product(roles, topics, (None, *shown)):
        raw = {"kind": "count", "topic": topic, "roles": {"1": role}}
        # A count leaves the search as it is, whatever the planner answers.
        raw["limits"] = {"period": "remove"}
        if shown:
            raw["record"] = record
        reply = read_reply(
            json.dumps(raw), query, state, mentions, shown, Reading(allowed)
        )
        counted = None
        if not record and role in {"include", "near"}:
            kind = "near" if role == "near" else "prefer"
            counted = SearchState(topic=state.topic, place=f"{kind}:{code}")
        assert not reply.limits
        assert count_scope(request, reading, reply) == counted


@pytest.mark.parametrize(
    "query",
    [
        "How many of these?",
        "其中有幾筆？",
        "其中有多少筆？",
        "其中有幾個資料集？",
        "這些有幾筆？",
    ],
)
def test_count_the_current_subject(query):
    state = SearchState(topic="潮汐")
    request = TurnRequest(query=query, state=state)
    reading = MessageReading(state, read_mentions(query), False)
    assert count_scope(request, reading, Reply(kind="count")) == state
