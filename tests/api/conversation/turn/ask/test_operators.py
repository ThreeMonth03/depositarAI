"""Check signed conditions and labels from the request to retrieval."""

import json

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import planner_request
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.topic_text import (
    only_conditions,
    own_words,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.conditions import public_conditions
from depositarai.api.retrieval.schemas import RetrievalRequest

from .fixtures import replied


def offered_roles(query, state):
    request = planner_request(query, state, read_mentions(query), {})
    slots = request.reply_schema["properties"]["roles"]["properties"]
    offers = [slot["enum"] for slot in slots.values()]
    conditions = json.loads(request.message)["conditions"]
    assert offers == [item["roles"] for item in conditions.values()]
    return offers


def retrieval(state):
    return RetrievalRequest.model_validate(
        {
            "query": state.topic,
            "conditions": public_conditions(state.model_dump()),
        }
    )


@pytest.mark.parametrize(
    ("query", "topic", "value"),
    [("birds -PDF", "birds", "PDF"), ("水鳥 -CSV", "水鳥", "CSV")],
)
def test_minus_rejects_the_format(query, topic, value):
    state = SearchState()
    assert offered_roles(query, state) == [["unsure", "exclude"]]
    assert own_words(query, read_mentions(query)) == topic
    with pytest.raises(ValueError, match="schema"):
        replied(
            query, state, {}, kind="new_search", topic=topic, roles=["include"]
        )
    reply = replied(
        query, state, {}, kind="new_search", topic=query, roles=["exclude"]
    )
    applied = apply_roles(
        state, read_mentions(query), reply.roles, reply.topic, reply.kind
    )
    assert applied.state.topic == topic
    assert applied.state.formats is not None
    assert applied.state.formats.exclude == [value]
    assert retrieval(applied.state).conditions.formats == applied.state.formats
    assert not applied.notices


@pytest.mark.parametrize(
    ("query", "topic", "bound"),
    [
        ("birds before:2020", "birds", "until"),
        ("birds before: 2020", "birds", "until"),
        ("birds after: 2020", "birds", "from"),
        ("水鳥 before:2020", "水鳥", "until"),
        ("birds after:2020", "birds", "from"),
        ("水鳥 since：2020", "水鳥", "from"),
    ],
)
def test_colon_bound_sets_one_end(query, topic, bound):
    state = SearchState()
    assert offered_roles(query, state) == [["unsure", bound]]
    mentions = read_mentions(query)
    assert own_words(query, mentions) == topic
    reply = replied(
        query, state, {}, kind="new_search", topic=query, roles=[bound]
    )
    applied = apply_roles(
        state, mentions, reply.roles, reply.topic, reply.kind
    )
    assert applied.state.topic == topic
    assert applied.state.time is not None
    assert applied.state.time.start == ("2020" if bound == "from" else None)
    assert applied.state.time.end == ("2020" if bound == "until" else None)
    period = retrieval(applied.state).conditions.time
    assert period is not None
    assert period.start == ("2020-01-01" if bound == "from" else None)
    assert period.end == ("2020-12-31" if bound == "until" else None)


@pytest.mark.parametrize(
    ("query", "values"),
    [
        ("filetype:pdf", ["PDF"]),
        ("filetype: pdf", ["PDF"]),
        ("格式： CSV", ["CSV"]),
        ("format:csv", ["CSV"]),
        ("格式：CSV", ["CSV"]),
        ("format:csv OR format:pdf", ["CSV", "PDF"]),
        ("格式：CSV 或 格式：PDF", ["CSV", "PDF"]),
    ],
)
def test_format_labels_belong_to_the_values(query, values):
    state = SearchState()
    assert offered_roles(query, state) == [["unsure", "include"]] * len(values)
    mentions = read_mentions(query)
    assert [m.values[0] for m in mentions] == values
    assert only_conditions(query, mentions)
    assert {m.run for m in mentions} == {0}
    message = f"birds {query}"
    reply = replied(
        message,
        state,
        {},
        kind="new_search",
        topic=message,
        roles=["include"] * len(values),
    )
    applied = apply_roles(
        state, read_mentions(message), reply.roles, reply.topic, reply.kind
    )
    assert applied.state.topic == "birds"
    assert applied.state.formats is not None
    assert applied.state.formats.include == values
    assert applied.state.formats.mode == "any"
    assert retrieval(applied.state).conditions.formats == applied.state.formats


@pytest.mark.parametrize(
    ("query", "value"),
    [
        ("不用 CSV 了", "CSV"),
        ("不用 CSV 了吧", "CSV"),
        ("不用 PDF 檔了", "PDF"),
        ("不用 PDF 格式了", "PDF"),
        ("不用限定 PDF", "PDF"),
        ("no longer only CSV", "CSV"),
    ],
)
def test_ending_a_format_limit_lifts_it(query, value):
    state = SearchState.model_validate(
        {"topic": "birds", "formats": {"include": [value]}}
    )
    assert offered_roles(query, state) == [["unsure", "remove"]]
    mentions = read_mentions(query)
    assert only_conditions(query, mentions)
    reply = replied(
        query, state, {}, kind="refine", topic=None, roles=["remove"]
    )
    applied = apply_roles(
        state, mentions, reply.roles, reply.topic, reply.kind
    )
    assert applied.state == SearchState(topic="birds")
    assert not applied.notices


@pytest.mark.parametrize(
    "query", ["birds format:csv OR pdf", "birds 格式：CSV 或 PDF"]
)
def test_one_label_can_head_a_list(query):
    state = SearchState()
    mentions = read_mentions(query)
    assert [item.text.upper() for item in mentions] == ["CSV", "PDF"]
    assert own_words(query, mentions) == "birds"
    reply = replied(
        query,
        state,
        {},
        kind="new_search",
        topic=query,
        roles=["include", "include"],
    )
    applied = apply_roles(
        state, mentions, reply.roles, reply.topic, reply.kind
    )
    assert applied.state == SearchState.model_validate(
        {"topic": "birds", "formats": {"include": ["CSV", "PDF"]}}
    )


@pytest.mark.parametrize(
    "query",
    [
        "T-26 tide gauge",
        "A-1 站",
        "PM2.5 -",
        "不用 GIS 軟體的資料",
        '"Birds -PDF"',
        "「格式：CSV」",
        "《水鳥 CSV》",
        "T-PDF station",
    ],
)
def test_names_and_titles_have_no_sign(query):
    assert all(not m.signed for m in read_mentions(query))
    if query != "T-PDF station":
        assert not read_mentions(query)


@pytest.mark.parametrize(
    "query",
    [
        "ID-before:2020",
        "T-format:pdf",
        "A-PDF",
        "2015-2018",
        "2020-01-01",
        '"before:2020"',
        "-PDF-3",
        "site:format:csv",
    ],
)
def test_signs_stop_at_token_edges(query):
    assert not any(m.signed for m in read_mentions(query))


def test_a_minus_does_not_spread_to_the_next_format():
    query = "birds -PDF, format:csv"
    state = SearchState()
    assert offered_roles(query, state) == [
        ["unsure", "exclude"],
        ["unsure", "include"],
    ]
    reply = replied(
        query,
        state,
        {},
        kind="new_search",
        topic=query,
        roles=["exclude", "include"],
    )
    applied = apply_roles(
        state, read_mentions(query), reply.roles, reply.topic, reply.kind
    )
    assert applied.state == SearchState.model_validate(
        {"topic": "birds", "formats": {"include": ["CSV"], "exclude": ["PDF"]}}
    )
