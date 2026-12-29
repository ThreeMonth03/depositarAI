"""Check how the planner returns to an earlier search."""

import json
from unittest.mock import Mock

import pytest

from depositarai.api.conversation.turn.ask import (
    Before,
    Reading,
    generate,
    planner_request,
)
from depositarai.api.conversation.turn.prompts import EARLIER, PROMPT
from depositarai.api.conversation.turn.roles import KINDS
from depositarai.api.conversation.wire.types import SearchState
from depositarai.ollama import AnswerModelClient

from .fixtures import IBIS, SHOWN, replied

OTTERS = SearchState.model_validate(
    {"topic": "水獺", "formats": {"include": ["CSV"]}}
)
WETLANDS = SearchState.model_validate(
    {"topic": "濕地", "time": {"start": "2015", "end": "2018"}}
)


def went_back(query, **reply):
    reply = {"topic": None, "kind": "refine", "record": None, **reply}
    reading = Reading((*KINDS, "count"), earlier=[OTTERS, WETLANDS])
    return replied(query, IBIS, reading=reading, **reply)


def test_only_earlier_searches_let_a_message_return_to_one():
    planner = Mock(spec_set=AnswerModelClient)
    for searches, prompt in (
        ([], PROMPT),
        ([OTTERS, WETLANDS], PROMPT + EARLIER),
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
    ("query", "plan", "base", "topic"),
    [
        ("回到水獺", {"back_to": 1, "roles": {}}, OTTERS, None),
        (
            "回到水獺",
            {"back_to": 1, "topic": "水獺", "roles": {}},
            OTTERS,
            None,
        ),
        (
            "回到濕地，看底泥的",
            {"back_to": 2, "topic": "底泥", "roles": {}},
            WETLANDS,
            "濕地 底泥",
        ),
        # The words of a title say nothing about the search.
        (
            "回到濕地",
            {"back_to": 2, "topic": SHOWN[1], "roles": {}},
            WETLANDS,
            None,
        ),
        (
            "那夜鷺呢",
            {"back_to": None, "topic": "夜鷺", "roles": {}},
            None,
            "朱鷺 夜鷺",
        ),
        # The planner copied the message, which only names the search.
        (
            "回到剛才那個",
            {"back_to": 1, "topic": "回到剛才那個", "roles": {}},
            OTTERS,
            None,
        ),
        (
            "back to otters",
            {"back_to": 1, "topic": "back to otters", "roles": {}},
            OTTERS,
            None,
        ),
        (
            "Back to 濕地, sediment, only CSV",
            {
                "back_to": 2,
                "topic": "Back to 濕地, sediment, only CSV",
                "roles": {"1": "only"},
            },
            WETLANDS,
            "濕地 sediment",
        ),
        (
            "濕地那次，加上沉積物",
            {"back_to": 2, "topic": "濕地那次，加上沉積物", "roles": {}},
            WETLANDS,
            "濕地 加上沉積物",
        ),
        # The return can also stand last, and a part of it can be copied.
        (
            "salt marshes, back to 濕地",
            {
                "back_to": 2,
                "topic": "salt marshes, back to 濕地",
                "roles": {},
            },
            WETLANDS,
            "濕地 salt marshes",
        ),
        (
            "加上沉積物，換回濕地",
            {"back_to": 2, "topic": "加上沉積物，換回濕地", "roles": {}},
            WETLANDS,
            "濕地 加上沉積物",
        ),
        (
            "please go back to 濕地, sediment",
            {"back_to": 2, "topic": "back to 濕地, sediment", "roles": {}},
            WETLANDS,
            "濕地 sediment",
        ),
        (
            "請回到濕地",
            {"back_to": 2, "topic": "回到濕地", "roles": {}},
            WETLANDS,
            None,
        ),
        # 回波 is an echo and no return.
        (
            "回到濕地，雷達回波",
            {"back_to": 2, "topic": "雷達回波", "roles": {}},
            WETLANDS,
            "濕地 雷達回波",
        ),
        # The name of the search in the other language adds nothing.
        (
            "back to the otters",
            {"back_to": 1, "topic": "otters", "roles": {}},
            OTTERS,
            None,
        ),
        (
            "back to the otters with GPS",
            {"back_to": 1, "topic": "GPS", "roles": {}},
            OTTERS,
            "水獺 GPS",
        ),
        # A replacement is the whole new subject.
        (
            "回到水獺那次，但改成石虎",
            {"kind": "replace", "back_to": 1, "topic": "石虎", "roles": {}},
            OTTERS,
            "石虎",
        ),
        (
            "back to 濕地, but salt marshes instead",
            {
                "kind": "replace",
                "back_to": 2,
                "topic": "salt marshes",
                "roles": {},
            },
            WETLANDS,
            "salt marshes",
        ),
        (
            "換回水獺",
            {"kind": "replace", "back_to": 1, "topic": "水獺", "roles": {}},
            OTTERS,
            None,
        ),
    ],
)
def test_a_return_brings_back_the_whole_earlier_search(
    query, plan, base, topic
):
    reply = went_back(query, **plan)
    assert (reply.kind, reply.topic, reply.base) == ("refine", topic, base)


def test_a_count_can_return_to_an_earlier_search():
    plan = {"kind": "count", "back_to": 2, "roles": {}}
    reply = went_back("濕地那次有幾筆", **plan)
    assert (reply.kind, reply.base) == ("count", WETLANDS)


def test_a_dataset_question_does_not_change_the_search():
    plan = {"kind": "record_question", "back_to": 1, "roles": {}}
    assert went_back("水獺那次的調查是誰做的", **plan).base is None


@pytest.mark.parametrize("number", [0, 3, "1"])
def test_only_the_number_of_an_earlier_search_is_read(number):
    with pytest.raises(ValueError, match="schema"):
        went_back("回到水獺", back_to=number, roles={})
