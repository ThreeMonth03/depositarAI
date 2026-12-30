"""Check record questions, written positions and list references."""

import json
from unittest.mock import Mock

import pytest

from depositarai.api.conversation.turn.ask import (
    generate,
    list_request,
    planner_request,
    reply_schema,
)
from depositarai.api.conversation.turn.prompts import WHICH_LIST
from depositarai.api.conversation.turn.reply import (
    Reading,
    read_list,
    read_reply,
)
from depositarai.api.conversation.wire.types import EVERY_DATASET, SearchState
from depositarai.ollama import AnswerModelClient
from tests.support.dataset_fixtures import with_usual

from .fixtures import IBIS, SHOWN, replied


@pytest.mark.parametrize(
    ("query", "reading", "choice"),
    [
        ("臺南2021年的資料", Reading(), {"record": None}),
        ("第一筆有臺南2021年的橋梁資料嗎", Reading(), {}),
        (
            "臺南2021年的橋梁資料",
            Reading(open_question=True),
            {"record": None},
        ),
        ("臺南2021年的橋梁資料", Reading(), {"record": 2}),
    ],
)
def test_a_place_and_year_alone_do_not_override_a_record_question(
    query, reading, choice
):
    reply = replied(
        query,
        IBIS,
        reading=reading,
        kind="record_question",
        topic=None,
        roles=["include", "include"],
        **choice,
    )
    assert reply.kind == "record_question"


NO_RECORD = {"record": None}
A_RECORD = ("record_question", None)


@pytest.mark.parametrize(
    ("query", "topic", "choice", "state", "expected"),
    [
        # The words of the message look for something.
        ("有沒有巢位", "巢位", NO_RECORD, IBIS, ("refine", "朱鷺 巢位")),
        (
            "有沒有巢位",
            "巢位",
            NO_RECORD,
            SearchState(),
            ("new_search", "巢位"),
        ),
        # A number, also one in the message, or no words of its own ask about
        # the datasets on the page.
        ("水獺有巢位嗎", "巢位", {"record": 2}, IBIS, A_RECORD),
        ("第二筆有巢位嗎", "巢位", {}, IBIS, A_RECORD),
        ("這些有什麼不同", None, NO_RECORD, IBIS, A_RECORD),
        # A title names a dataset, and no search.
        ("目擊的那個", SHOWN[2], NO_RECORD, IBIS, A_RECORD),
    ],
)
def test_a_question_about_no_dataset_can_be_a_search(
    query, topic, choice, state, expected
):
    reply = replied(
        query,
        state,
        kind="record_question",
        roles={},
        topic=topic,
        **choice,
    )
    assert (reply.kind, reply.topic) == expected


def test_an_answer_to_which_dataset_is_no_search():
    """The program has asked, and the winter one names none of them."""
    reply = {"kind": "record_question", "roles": {}, "record": None}
    asked = Reading(open_question=True)
    for reading, kind in ((None, "refine"), (asked, "record_question")):
        read = replied(
            "冬天那個", IBIS, reading=reading, topic="冬天", **reply
        )
        assert read.kind == kind


def test_only_one_written_position_replaces_the_record_choice():
    for query in ("第二筆是誰做的？", "Who made the second one?"):
        request = planner_request(query, IBIS, (), SHOWN)
        fields = request.reply_schema["properties"]
        assert list(fields) == ["topic", "kind", "roles", "limits"]
        assert "record_question" in fields["kind"]["enum"]
        reply = with_usual(
            {"kind": "record_question", "roles": {}}, request.reply_schema
        )
        read = read_reply(json.dumps(reply), query, IBIS, (), SHOWN)
        assert read.kind == "record_question"
        for record in (None, 1):
            raw = json.dumps({**reply, "record": record})
            with pytest.raises(ValueError, match="schema"):
                read_reply(raw, query, IBIS, (), SHOWN)

    for query in (
        "「第二筆」",
        "第一筆或第二筆",
        "number 1 or number 2",
        "the winter survey",
    ):
        request = planner_request(query, IBIS, (), SHOWN)
        assert request.reply_schema == reply_schema(IBIS, (), SHOWN)


def test_the_question_about_the_list_names_each_subject():
    planner = Mock(spec_set=AnswerModelClient)
    generate(planner, list_request("水質的第二筆？", "公車", ["水質"]))
    ((prompt, message, schema), _) = planner.generate.call_args
    assert prompt == WHICH_LIST
    assert json.loads(message) == {
        "page": "公車",
        "before": ["水質"],
        "question": "水質的第二筆？",
    }
    assert schema["properties"]["list"]["enum"] == ["公車", "水質"]
    # A search that only browses has no subject.
    browse = list_request("第二筆？", None, ["水質"]).reply_schema
    assert browse["properties"]["list"]["enum"][1:] == ["水質"]
    assert planner.generate.call_args.kwargs["max_tokens"] < 1000


@pytest.mark.parametrize(
    ("words", "subject", "number"),
    [
        ("風力的", "風力", 2),
        ("風力的", "石牆", 1),
        ("風力的", "青蛙", 0),
        # Without words of the question, it is the list on the page.
        (None, "風力", 0),
        ("風的", "風力", 0),
        (" ", "風力", 0),
    ],
)
def test_only_words_of_the_question_lead_to_an_earlier_list(
    words, subject, number
):
    reply = json.dumps({"words": words, "list": subject})
    given = "風力的第三筆 呢", "青蛙", ["石牆", "風力"]
    assert read_list(reply, *given) == number


@pytest.mark.parametrize(
    "reply",
    [
        {"words": "風力的", "list": "海岸"},
        {"words": 3, "list": "風力"},
        {"words": "", "list": "風力"},
        {"words": "風力的", "list": 2},
        {"list": "風力"},
        {"words": "風力的", "list": "風力", "rank": 3},
    ],
)
def test_a_list_reply_in_another_form_is_refused(reply):
    with pytest.raises(ValueError):
        read_list(json.dumps(reply), "風力的第三筆呢", "青蛙", ["風力"])


def test_an_earlier_subject_like_the_present_one_is_the_page():
    given = "所有資料的第一筆", None, [EVERY_DATASET, "風力"]
    schema = list_request(*given).reply_schema
    assert schema["properties"]["list"]["enum"] == [EVERY_DATASET, "風力"]
    reply = json.dumps({"words": "所有資料", "list": EVERY_DATASET})
    assert read_list(reply, *given) == 0
