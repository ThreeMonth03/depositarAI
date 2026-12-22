"""Ask for a kind, a topic and one role per number, and nothing else."""

import json
import re

import pytest

from search.api.conversation.turn.ask import (
    PROMPT,
    Reply,
    ask,
    read_reply,
    reply_schema,
    turn_message,
)
from search.api.conversation.turn.mentions import read_mentions
from search.api.conversation.turn.roles import (
    KINDS,
    ROLES,
    SEARCH_KINDS,
    allowed_roles,
)
from search.api.conversation.wire_types import SearchState

pytestmark = pytest.mark.integration

YILAN = "10002"
CLOCK = {
    "reference_time": "2025-06-18T09:00:00+08:00",
    "timezone": "Asia/Taipei",
}

SHOWN = {1: "朱鷺族群調查", 2: "水獺目擊紀錄"}
IBIS = SearchState.model_validate(
    {
        "topic": "朱鷺",
        "time": {"start": "2004", "end": "2009"},
        "formats": {"mode": "any", "include": ["KML"], "exclude": ["PDF"]},
        "place": f"prefer:{YILAN}",
    }
)


def enums(schema):
    """Collect every closed vocabulary in the schema."""
    if isinstance(schema, dict):
        if "enum" in schema:
            yield schema["enum"]
        schema = list(schema.values())
    if isinstance(schema, list):
        for item in schema:
            yield from enums(item)


TERRACES = SearchState.model_validate(
    {
        "topic": "梯田",
        "time": {"start": "2019", "end": "2019"},
        "formats": {"include": ["PDF"]},
    }
)


def prompt_examples():
    """Yield the search in force, the message and the reply."""
    examples = PROMPT.partition("Messages and their replies.")[2]
    before, _, after = examples.partition("With a search in force")
    for state, part in ((SearchState(), before), (TERRACES, after)):
        pairs = re.findall(r"^([^{\n:]+)\n(\{.+?\})$", part, re.M | re.S)
        for message, reply in pairs:
            yield state, message, json.loads(reply.replace("\n", " "))


def test_prompt_is_short_and_defines_every_value():
    assert len(PROMPT.splitlines()) < 120
    defined = set(re.findall(r"^- (\w+):", PROMPT, re.M))
    roles = {role for values in ROLES.values() for role in values}
    assert set(KINDS) | roles <= defined


@pytest.mark.parametrize("example", list(prompt_examples()))
def test_prompt_examples_match_what_the_code_sends_and_accepts(example):
    state, message, reply = example
    mentions = read_mentions(message, CLOCK)
    schema = reply_schema(state, mentions, {})["properties"]
    assert reply["kind"] in schema["kind"]["enum"]
    offered = schema["roles"]["properties"]
    assert reply["roles"].keys() == offered.keys()
    for number, role in reply["roles"].items():
        assert role in offered[number]["enum"]


def test_prompt_shows_every_situation():
    examples = list(prompt_examples())
    # A kind shown in one language only would be chosen by language.
    shown = {
        (state.has_search, reply["kind"], message.isascii())
        for state, message, reply in examples
    }
    assert shown == {
        (True, kind, ascii_only)
        for kind in SEARCH_KINDS
        for ascii_only in (True, False)
    } | {(False, "new_search", True), (False, "new_search", False)}


def test_first_value_of_every_enum_changes_nothing():
    assert KINDS[0] == "clarify"
    assert {values[0] for values in ROLES.values()} == {"unsure"}
    mentions = read_mentions("2016年以後 花蓮 CSV .gpx 不限時間 不要 PDF")
    schema = reply_schema(IBIS, mentions, {})
    assert {values[0] for values in enums(schema)} == {"clarify", "unsure"}


def test_order_hook_reaches_every_enum_without_changing_its_members():
    mentions = read_mentions("2016年以後 花蓮 CSV")
    plain = list(enums(reply_schema(IBIS, mentions, SHOWN)))
    turned = list(
        enums(reply_schema(IBIS, mentions, SHOWN, lambda v: v[::-1]))
    )
    assert len(plain) == 5
    assert turned == [values[::-1] for values in plain]


def test_schema_offers_no_operand_value():
    mentions = read_mentions("2016年以後 花蓮 CSV")
    schema = reply_schema(IBIS, mentions, {})
    assert list(schema["properties"]) == ["kind", "roles", "topic"]
    offered = {value for values in enums(schema) for value in values}
    known = {role for values in ROLES.values() for role in values}
    assert offered <= known | set(KINDS)


@pytest.mark.parametrize(
    ("state", "shown", "absent"),
    [
        (SearchState(), {}, {"refine", "record_question"}),
        (SearchState(), SHOWN, {"refine"}),
        (IBIS, {}, {"record_question"}),
        (IBIS, SHOWN, set()),
    ],
)
def test_kinds_that_need_context_are_offered_with_it(state, shown, absent):
    schema = reply_schema(state, (), shown)["properties"]
    assert set(schema["kind"]["enum"]) == set(KINDS) - absent
    assert ("record" in schema) == bool(shown)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("2016年", {"unsure", "topic", "exclude", "include"}),
        ("改成 2016年", {"unsure", "topic", "exclude", "include"}),
        ("2004到2009年", {"unsure", "topic", "exclude", "remove", "include"}),
        (
            "2017年底前",
            {"unsure", "topic", "exclude", "include", "from", "until"},
        ),
        ("不限時間", {"unsure", "topic", "remove"}),
        ("不要 CSV", {"unsure", "exclude"}),
        # Beside KML in force, CSV either joins it or takes its place.
        ("CSV", {"unsure", "also", "only", "topic", "exclude"}),
        ("KML", {"unsure", "only", "topic", "remove", "exclude"}),
        (".gpx", {"unsure", "include", "only", "topic", "exclude"}),
    ],
)
def test_roles_offered_for_a_mention(query, expected):
    (mention,) = read_mentions(query)
    assert expected <= set(ROLES[mention.field])
    assert set(allowed_roles(mention, IBIS)) == expected


def test_a_reply_without_conditions_must_name_a_topic():
    """Otherwise an edit such as "rivers, not lakes" would change nothing."""
    for mentions, nullable in (((), False), (read_mentions("CSV"), True)):
        topic = reply_schema(IBIS, mentions, {})["properties"]["topic"]
        assert ("anyOf" in topic) == nullable


def test_message_uses_the_keys_that_the_prompt_explains():
    sent = json.loads(turn_message("也要 CSV", IBIS, read_mentions("CSV"), {}))
    assert sent["conditions"] == {
        "1": {"field": "file format", "phrase": "CSV"}
    }
    assert re.findall(r"^- (\w+): (?:what|the)", PROMPT, re.M)[:4] == [*sent]


def test_message_describes_the_search_in_words():
    sent = json.loads(turn_message("也要 CSV", IBIS, (), SHOWN))
    assert sent["shown"] == {"1": "朱鷺族群調查", "2": "水獺目擊紀錄"}
    assert sent["search"]["subject"] == "朱鷺"
    assert sent["search"]["file format"] == "KML, not PDF"
    assert "宜蘭" in sent["search"]["place"]


def test_the_wording_alone_keeps_a_limit():
    mentions = read_mentions("改查水獺，年份照舊，也要 CSV")
    sent = json.loads(turn_message("改查水獺", IBIS, mentions, {}))
    roles = reply_schema(IBIS, mentions, {})["properties"]["roles"]
    assert [*sent["conditions"]] == roles["required"] == ["2"]


def test_only_the_first_twelve_mentions_are_numbered():
    query = "、".join(f"{year}年" for year in range(1990, 2004))
    mentions = read_mentions(query)
    assert len(mentions) == 14
    sent = json.loads(turn_message(query, SearchState(), mentions, {}))
    schema = reply_schema(SearchState(), mentions, {})
    assert len(sent["conditions"]) == 12
    assert len(schema["properties"]["roles"]["properties"]) == 12


FROGS = SearchState.model_validate(
    {"topic": "frogs", "formats": {"include": ["PDF"]}}
)


def replied(query, state=FROGS, shown=SHOWN, **reply):
    """Read a reply whose roles are numbered in the order given."""
    if isinstance(roles := reply.get("roles"), list):
        reply["roles"] = {str(n): role for n, role in enumerate(roles, 1)}
    text = json.dumps(reply, ensure_ascii=False)
    return read_reply(text, query, state, read_mentions(query), shown)


def test_reads_a_reply_that_answers_every_number():
    query = "白頭翁要 CSV，2016 年以後"
    reply = {"kind": "refine", "roles": ["only", "include"], "topic": "白頭翁"}
    assert replied(query, record=None, **reply) == Reply(
        "refine", "白頭翁", {"1": "only", "2": "include"}, None
    )
    assert replied(
        "第二筆有哪些欄位",
        kind="record_question",
        roles=[],
        topic=None,
        record=2,
    ) == Reply("record_question", None, {}, 2)


GOOD = {"kind": "refine", "roles": ["also", "also"], "topic": None}


@pytest.mark.parametrize(
    "wrong",
    [
        {"roles": ["only"]},
        {"roles": {"1": "only"}},
        {"roles": {str(n): "also" for n in (1, 2, 13)}},
        {"roles": ["also", "from"]},
        {"roles": ["also", 3]},
        {"kind": "search"},
        {"topic": 5},
        {"topic": ""},
        {"topic": "x" * 2_000},
        {"record": 9},
        {"record": True},
        {"note": "more"},
    ],
)
def test_a_reply_outside_the_schema_is_refused(wrong):
    query = "Use CSV and JSON"
    assert replied(query, **GOOD, record=None).roles == {
        "1": "also",
        "2": "also",
    }
    with pytest.raises(ValueError, match="schema"):
        replied(query, **{**GOOD, "record": None, **wrong})
    with pytest.raises(ValueError, match="schema"):
        replied(query, **{**GOOD, "record": None, **wrong}, shown={})


@pytest.mark.parametrize(
    ("query", "topic", "sourced"),
    [
        ("Use CSV", "weather", False),
        ("Use CSV", "frogs", True),
        ("Use CSV", "frog", True),
        ("Use CSV", "frogs weather", False),
        ("要 CSV", "氣象觀測", False),
        ("白頭翁的 CSV", "白頭翁", True),
        ("臺灣獼猴的 CSV", "台灣獼猴", True),
        ("Ｂａｔｓ in CSV", "bats", True),
        ("the counties with bats, CSV", "bats county", True),
        # Naming the shown subject in the message is the user's own word.
        ("weather in CSV", "weather", True),
        ("weather in CSV", "rainfall records", False),
    ],
)
def test_a_topic_comes_from_the_message_or_the_search(query, topic, sourced):
    shown = {1: "Weather", 2: "氣象觀測站"}
    reply = {"kind": "refine", "roles": ["only"], "record": None}
    if sourced:
        assert replied(query, shown=shown, topic=topic, **reply).topic == topic
    else:
        with pytest.raises(ValueError, match="message"):
            replied(query, shown=shown, topic=topic, **reply)


@pytest.mark.parametrize(
    ("query", "topic", "kind"),
    [
        # The planner took the subject from the search in force.
        ("只要宜蘭的", "白頭翁", "refine"),
        ("只要宜蘭的", "宜蘭白頭翁", "refine"),
        ("不要 PDF", "白頭翁", "refine"),
        ("no yearbooks, please", "白頭翁", "refine"),
        # The message names a subject of its own.
        ("重新找白頭翁", "白頭翁", "new_search"),
        ("宜蘭的水獺", "水獺", "new_search"),
        ("宜蘭有什麼 CSV", None, "new_search"),
    ],
)
def test_a_new_search_has_a_subject_of_its_own(query, topic, kind):
    state = SearchState(topic="白頭翁")
    roles = {str(n): "unsure" for n, _ in enumerate(read_mentions(query), 1)}
    reply = replied(
        query, state, {}, kind="new_search", roles=roles, topic=topic
    )
    assert (reply.kind, reply.topic) == (kind, topic)


@pytest.mark.parametrize(
    "text", ["", "[]", "null", '{"kind": ', '{"a": 1, "a": 2}']
)
def test_unreadable_reply_is_an_error(text):
    with pytest.raises(ValueError):
        read_reply(text, "蛙類", SearchState(), (), {})


def test_message_bounds_the_shown_titles():
    shown = dict.fromkeys(range(1, 60), "x" * 100000)
    sent = json.loads(turn_message("蛙類", IBIS, (), shown))
    assert [*sent["shown"]] == [str(rank) for rank in range(1, 21)]
    assert {len(title) for title in sent["shown"].values()} == {128}
    record = reply_schema(IBIS, (), shown)["properties"]["record"]
    assert max(next(enums(record["anyOf"][1]))) == 20


def test_asks_through_the_planner_with_a_constrained_reply():
    calls = []

    class Fake:
        def generate(self, prompt, query, schema, **options):
            calls.append((prompt, json.loads(query), schema, options))
            return {"status": "ok"}

    mentions = read_mentions("也要 CSV")
    assert ask(Fake(), "也要 CSV", IBIS, mentions, {}) == {"status": "ok"}
    ((prompt, message, schema, options),) = calls
    assert prompt == PROMPT
    assert message["message"] == "也要 CSV"
    assert schema == reply_schema(IBIS, mentions, {})
    assert options == {"think": "low", "constrain_final": True}
