"""Check how the planner sees conditions, titles and catalog filters."""

import json
import re

import pytest

from depositarai.api.conversation.turn.ask import (
    planner_request,
    reply_schema,
    turn_message,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.prompts import PROMPT
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.choices import CHOICES

from .fixtures import IBIS, SHOWN, enums


def test_message_uses_the_keys_that_the_prompt_explains():
    sent = json.loads(turn_message("也要 CSV", IBIS, read_mentions("CSV"), {}))
    assert sent["conditions"] == {
        "1": {
            "field": "file format",
            "phrase": "CSV",
            "roles": ["unsure", "also", "only", "topic"],
        }
    }
    described = re.findall(r"^- (\w+): (?:what|the)", PROMPT, re.M)[:4]
    assert described == [*sent]
    # The titles must not stand between the message and the reply.
    assert described[-1] == "message"


@pytest.mark.parametrize(
    "query", ["2016年以後 花蓮 CSV", "不限時間 不要 PDF", "2016 .gpx"]
)
def test_the_planner_reads_the_roles_that_the_schema_offers(query):
    mentions = read_mentions(query)
    request = planner_request(query, IBIS, mentions, {})
    listed = json.loads(request.message)["conditions"]
    offered = request.reply_schema["properties"]["roles"]["properties"]
    assert listed.keys() == offered.keys()
    for number, item in listed.items():
        assert item["roles"] == offered[number]["enum"]


def test_message_describes_the_search_in_words():
    sent = json.loads(turn_message("也要 CSV", IBIS, (), SHOWN))
    assert sent["shown"] == {"1": "朱鷺族群調查", "2": "水獺目擊紀錄"}
    assert sent["search"]["subject"] == "朱鷺"
    assert sent["search"]["file format"] == "KML, not PDF"
    assert "宜蘭" in sent["search"]["place"]


def test_the_planner_can_tell_all_of_these_files_from_one_of_them():
    state = SearchState.model_validate(
        {
            "browse": True,
            "formats": {"include": ["CSV", "PDF"], "mode": "all"},
            "extensions": {"include": ["csv", "tsv"]},
        }
    )
    sent = json.loads(turn_message("tides", state, (), {}))
    # A list of every dataset has no subject.
    assert sent["search"] == {
        "file format": "CSV and PDF",
        "file suffix": "csv or tsv",
    }


@pytest.mark.parametrize("choice", CHOICES, ids=lambda one: one.name)
def test_the_planner_sees_a_filter_but_no_words_of_the_catalog(choice):
    """Only a value that the table of the conditions names is sent."""
    title = next(iter(choice.catalog_labels), "We measure rivers. 測量河水。")
    named = [*choice.value_labels][:1]
    label = f"dataset {choice.label.en.lower()}"
    for group, sent in (
        ({"include": [title]}, "one selected"),
        ({"exclude": [title]}, "one excluded"),
        (
            {"include": [title, "x"], "exclude": ["y"]},
            "2 selected, one excluded",
        ),
        ({"include": [title, *named, "x"]}, f"{2 + len(named)} selected"),
        *[({"exclude": named}, f"not {value}") for value in named],
    ):
        state = SearchState.model_validate(
            {"topic": "朱鷺", choice.name: group}
        )
        for message in (
            "取消發布者限制，也要 CSV",
            "any data type is fine",
            "那宜蘭呢",
        ):
            mentions = read_mentions(message)
            request = planner_request(message, state, mentions, SHOWN)
            search = json.loads(request.message)["search"]
            assert search == {"subject": "朱鷺", label: sent}, message
            assert "rivers" not in request.model_dump_json()
            assert "河水" not in str(request)


def test_the_wording_alone_keeps_a_limit():
    query = "改查水獺，年份照舊，也要 CSV"
    mentions = read_mentions(query)
    sent = json.loads(turn_message(query, IBIS, mentions, {}))
    schema = reply_schema(IBIS, mentions, {}, query=query)
    roles = schema["properties"]["roles"]
    assert [*sent["conditions"]] == roles["required"] == ["2"]


def test_only_the_first_twelve_mentions_are_numbered():
    query = "、".join(f"{year}年" for year in range(1990, 2004))
    mentions = read_mentions(query)
    assert len(mentions) == 14
    sent = json.loads(turn_message(query, SearchState(), mentions, {}))
    schema = reply_schema(SearchState(), mentions, {})
    assert len(sent["conditions"]) == 12
    assert len(schema["properties"]["roles"]["properties"]) == 12


def test_message_bounds_the_shown_titles():
    shown = dict.fromkeys(range(1, 60), "x" * 100000)
    sent = json.loads(turn_message("蛙類", IBIS, (), shown))
    assert [*sent["shown"]] == [str(rank) for rank in range(1, 21)]
    assert {len(title) for title in sent["shown"].values()} == {128}
    record = reply_schema(IBIS, (), shown)["properties"]["record"]
    assert max(next(enums(record["anyOf"][1]))) == 20
