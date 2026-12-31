"""Check how the planner returns to an earlier search."""

import json
from unittest.mock import Mock

import pytest

from depositarai.api.conversation.turn.ask import (
    REPLACE,
    Before,
    generate,
    planner_request,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.prompts import EARLIER, LIMITS, PROMPT
from depositarai.api.conversation.turn.reply import Reading
from depositarai.api.conversation.turn.roles import KINDS
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.ollama import AnswerModelClient

from .fixtures import IBIS, SHOWN, replied

OTTERS = SearchState.model_validate(
    {"topic": "水獺", "formats": {"include": ["CSV"]}}
)
WETLANDS = SearchState.model_validate(
    {"topic": "濕地", "time": {"start": "2015", "end": "2018"}}
)
SEARCHES = {1: OTTERS, 2: WETLANDS}


def went_back(query, state=IBIS, **reply):
    """Read a reply after the searches for otters and for wetlands."""
    reply = {
        "topic": None,
        "kind": "refine",
        "record": None,
        "roles": {},
        **reply,
    }
    reading = Reading((*KINDS, "count"), earlier=[*SEARCHES.values()])
    return replied(query, state, reading=reading, **reply)


def test_only_earlier_searches_let_a_message_return_to_one():
    planner = Mock(spec_set=AnswerModelClient)
    for searches, prompt in (
        ([], PROMPT + LIMITS),
        ([OTTERS, WETLANDS], PROMPT + LIMITS + EARLIER),
    ):
        request = planner_request(
            "回到水獺", IBIS, (), SHOWN, before=Before(searches=searches)
        )
        generate(planner, request)
        ((sent, message, schema), _) = planner.generate.call_args
        assert sent == prompt
        assert ("earlier" in json.loads(message)) == bool(searches)
        assert ("back_to" in schema["properties"]) == bool(searches)
    assert json.loads(message)["earlier"] == {
        "1": {"subject": "水獺", "file format": "CSV"},
        "2": {"subject": "濕地", "period": "2015～2018 年"},
    }
    offered = schema["properties"]["back_to"]["anyOf"]
    assert offered == [{"type": "null"}, {"type": "integer", "enum": [1, 2]}]


@pytest.mark.parametrize(
    ("query", "back_to", "planned", "expected"),
    [
        ("回到水獺", 1, None, None),
        ("回到水獺", 1, "水獺", None),
        ("回到濕地，看底泥的", 2, "底泥", "濕地 底泥"),
        # The words of a title say nothing about the search.
        ("回到濕地", 2, SHOWN[1], None),
        # The planner copied the message, which only names the search.
        ("回到剛才那個", 1, "回到剛才那個", None),
        ("back to otters", 1, "back to otters", None),
        ("濕地那次，加上沉積物", 2, "濕地那次，加上沉積物", "濕地 加上沉積物"),
        # The return can also stand last, and a part of it can be copied.
        (
            "salt marshes, back to 濕地",
            2,
            "salt marshes, back to 濕地",
            "濕地 salt marshes",
        ),
        ("加上沉積物，換回濕地", 2, "加上沉積物，換回濕地", "濕地 加上沉積物"),
        (
            "please go back to 濕地, sediment",
            2,
            "back to 濕地, sediment",
            "濕地 sediment",
        ),
        ("請回到濕地", 2, "回到濕地", None),
        # 回波 is an echo and no return.
        ("回到濕地，雷達回波", 2, "雷達回波", "濕地 雷達回波"),
        # The name of the search in the other language adds nothing.
        ("back to the otters", 1, "otters", None),
        ("back to the otters with GPS", 1, "GPS", "水獺 GPS"),
    ],
)
def test_a_return_brings_back_the_whole_earlier_search(
    query, back_to, planned, expected
):
    reply = went_back(query, back_to=back_to, topic=planned)
    assert (reply.kind, reply.topic) == ("refine", expected)
    assert reply.base == SEARCHES[back_to]


@pytest.mark.parametrize("kind", ["refine", REPLACE, "new_search"])
@pytest.mark.parametrize(
    "removed",
    [
        ["period"],
        ["file format"],
        ["period", "file format"],
        ["period", "file format", "place"],
    ],
)
@pytest.mark.parametrize(
    "query", ["回到濕地，其他條件不變", "回到濕地，年代隨緣"]
)
def test_a_return_brings_back_every_limit(query, removed, kind):
    """The answers can be about the search that the message leaves."""
    limits = dict.fromkeys(("period", "file format", "place"), "keep")
    limits |= dict.fromkeys(removed, "remove")
    reply = went_back(query, back_to=2, kind=kind, topic="濕地", limits=limits)
    assert (reply.kind, reply.topic) == ("refine", None)
    assert (reply.base, reply.limits) == (WETLANDS, {})


def test_a_format_kept_only_in_the_current_search_still_has_a_role():
    query = "回到水獺，保留 KML"
    request = planner_request(
        query,
        IBIS,
        read_mentions(query),
        {},
        before=Before(searches=[OTTERS]),
    )
    roles = request.reply_schema["properties"]["roles"]
    assert roles["required"] == ["1"]


def test_no_answer_ends_a_limit_that_only_an_earlier_search_has():
    birds = SearchState(topic="夜鷺", formats=OTTERS.formats)
    limits = {"file format": "keep", "period": "remove"}
    reply = went_back("年代隨緣", birds, back_to=None, limits=limits)
    assert reply.limits == {}


def test_a_message_without_a_return_stays_in_the_current_search():
    reply = went_back("那夜鷺呢", back_to=None, topic="夜鷺")
    assert (reply.kind, reply.topic) == ("refine", "朱鷺 夜鷺")
    assert reply.base is None


def test_a_return_names_only_the_extra_words_that_did_not_fit():
    base = SearchState(topic="濕" * (MAX_QUERY_CHARS - 3))
    reading = Reading(earlier=[base])
    for words in ("泥沙", "泥沙量"):
        reply = replied(
            f"回到濕地，加上{words}",
            IBIS,
            reading=reading,
            kind="refine",
            topic=words,
            back_to=1,
            roles={},
        )
        if words == "泥沙":
            assert reply.topic == f"{base.topic} {words}"
        else:
            assert (reply.topic, reply.left_out) == (None, words)


def test_a_return_with_a_format_keeps_only_the_added_subject():
    query = "Back to 濕地, sediment, only CSV"
    reply = went_back(query, back_to=2, topic=query, roles={"1": "only"})
    assert (reply.kind, reply.topic) == ("refine", "濕地 sediment")
    assert reply.base == WETLANDS


@pytest.mark.parametrize(
    ("query", "back_to", "planned", "expected"),
    [
        ("回到水獺那次，但改成石虎", 1, "石虎", "石虎"),
        (
            "back to 濕地, but salt marshes instead",
            2,
            "salt marshes",
            "salt marshes",
        ),
        ("換回水獺", 1, "水獺", None),
    ],
)
def test_a_replacement_is_the_whole_new_subject(
    query, back_to, planned, expected
):
    reply = went_back(query, kind="replace", back_to=back_to, topic=planned)
    assert (reply.kind, reply.topic) == ("refine", expected)
    assert reply.base == SEARCHES[back_to]


def test_a_count_can_return_to_an_earlier_search():
    plan = {"kind": "count", "back_to": 2}
    reply = went_back("濕地那次有幾筆", **plan)
    assert (reply.kind, reply.base) == ("count", WETLANDS)


def test_a_dataset_question_does_not_change_the_search():
    plan = {"kind": "record_question", "back_to": 1}
    assert went_back("水獺那次的調查是誰做的", **plan).base is None


@pytest.mark.parametrize("number", [0, 3, "1"])
def test_only_the_number_of_an_earlier_search_is_read(number):
    with pytest.raises(ValueError, match="schema"):
        went_back("回到水獺", back_to=number)
