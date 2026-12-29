"""Check when a change of subject keeps or clears the filters."""

import json

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import REPLACE, read_reply
from depositarai.api.conversation.turn.mention_parts import numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState

from .fixtures import IBIS, replied


@pytest.mark.parametrize(
    ("query", "topic", "kind"),
    [
        # The message drops the subject in force without naming it.
        ("改找石虎", "石虎", "new_search"),
        ("換成石虎", "石虎", "new_search"),
        ("any otters?", "otters", "new_search"),
        ("otters", "otters", "new_search"),
        ("先不找水位了，改看溪流昆蟲", "溪流昆蟲", "new_search"),
        ("Switch over to otters", "otters", "new_search"),
        ("Unrelated: otters", "otters", "new_search"),
        # The user corrects the subject in force.
        ("I meant otters", "otters", "refine"),
        ("不是，石虎", "石虎", "refine"),
        ("Same filters, find otters", "otters", "refine"),
        ("頭翁類都要", "頭翁類", "refine"),
        ("不是白頭翁，是烏頭翁", "烏頭翁", "refine"),
        ("打錯了，白頭翁應該是夜鷺", "夜鷺", "refine"),
    ],
)
def test_another_subject_starts_a_new_search(query, topic, kind):
    state = SearchState(topic="白頭翁")
    reply = replied(query, state, {}, kind=REPLACE, roles={}, topic=topic)
    assert (reply.kind, reply.topic) == (kind, topic)
    # The planner sometimes copies the message instead.
    copied = replied(query, state, {}, kind=REPLACE, roles={}, topic=query)
    assert copied.kind == kind


@pytest.mark.parametrize(
    ("query", "topic", "roles", "kind"),
    [
        ("search for otters instead", "otters", [], "new_search"),
        ("And otters instead?", "otters", [], "new_search"),
        ("And otters instead", "otters", [], "new_search"),
        (
            "search for otters instead, PDF only",
            "otters",
            ["only"],
            "new_search",
        ),
        ("I meant otters, PDF only", "otters", ["only"], "refine"),
        ("改找水獺，只要 PDF", "水獺", ["only"], "new_search"),
        ("我說的是水獺，只要 PDF", "水獺", ["only"], "refine"),
        ("CSV imports, PDF only", "imports", ["topic", "only"], "refine"),
        (
            "PDF readers, PDF only",
            "PDF readers",
            ["topic", "only"],
            "new_search",
        ),
    ],
)
def test_a_filter_beside_a_switch_or_correction(query, topic, roles, kind):
    state = SearchState(topic="bus stops")
    reply = replied(query, state, {}, kind=REPLACE, roles=roles, topic=topic)
    assert reply.kind == kind


@pytest.mark.parametrize(
    ("old", "query", "topic"),
    [
        ("降雨", "那風速呢", "風速"),
        ("rainfall", "and wind speed?", "wind speed"),
        ("rainfall", "What about wind speed?", "wind speed"),
        ("rainfall", "lightning strikes too", "lightning strikes"),
        ("降雨", "用電量呢？", "用電量"),
    ],
)
@pytest.mark.parametrize("kind", [REPLACE, "new_search"])
def test_a_linked_subject_keeps_the_limits(old, query, topic, kind):
    state = IBIS.updated({"topic": old})
    for planned in (topic, query):
        reply = replied(query, state, {}, kind=kind, roles={}, topic=planned)
        applied = apply_roles(state, (), reply.roles, reply.topic, reply.kind)
        assert reply.kind == "refine"
        assert applied.state == state.updated({"topic": topic})


@pytest.mark.parametrize(
    ("query", "topic", "kind"),
    [
        ("I meant snowfall", "snowfall", "refine"),
        ("No, snowfall", "snowfall", "refine"),
        ("I meant snowfall, not hail", "snowfall", "refine"),
        ("What about hail since 2020?", "hail since 2020", "refine"),
        ("我說的是降雪", "降雪", "refine"),
        ("應該是降雪", "降雪", "refine"),
        ("應該是降雪才對，不是冰雹", "降雪", "refine"),
        ("打錯了，應該是降雪", "降雪", "refine"),
        ("應該是降雪，改找水獺", "水獺", "new_search"),
        ("It should be snowfall, not hail", "snowfall", "refine"),
        ("I meant snowfall, find otters instead", "otters", "new_search"),
        ("不是，降雪", "降雪", "refine"),
        ("那日月潭附近的水質呢", "日月潭附近的水質", "refine"),
        ("換成 2020 年的水獺", "2020 年的水獺", "new_search"),
        ("search for otters instead", "otters", "new_search"),
    ],
)
def test_a_copied_message_leaves_only_the_subject(query, topic, kind):
    mentions = read_mentions(query)
    roles = dict.fromkeys(numbered(mentions), "include")
    raw = {"kind": REPLACE, "topic": query, "roles": roles}
    reply = read_reply(json.dumps(raw), query, IBIS, mentions, {})
    assert (reply.kind, reply.topic) == (kind, topic)


@pytest.mark.parametrize(
    ("query", "subject"),
    [
        ("I meant snowfall, only CSV", "snowfall"),
        ("我說的是降雪，只有 CSV", "降雪"),
        ("What about snowfall, only CSV?", "snowfall"),
        ("那降雪呢，只有 CSV", "降雪"),
    ],
)
def test_a_copied_follow_up_keeps_the_filter_out_of_the_subject(
    query, subject
):
    state = SearchState.model_validate(
        {"topic": "rain", "time": {"start": "2018", "end": "2018"}}
    )
    for planned in (subject, query):
        reply = replied(
            query, state, {}, kind=REPLACE, roles=["only"], topic=planned
        )
        applied = apply_roles(
            state, read_mentions(query), reply.roles, reply.topic, reply.kind
        )
        assert applied.state.topic == subject
        assert applied.state.time == state.time
        assert applied.state.formats.include == ["CSV"]


@pytest.mark.parametrize("kind", ["refine", REPLACE, "new_search"])
@pytest.mark.parametrize(
    ("query", "subject"),
    [
        ("I meant sleet", "sleet"),
        ("It should be sleet", "sleet"),
        ("should be ibis eggs", "ibis eggs"),
        ("應該是凍雨", "凍雨"),
        ("應該是朱鷺的蛋", "朱鷺的蛋"),
        ("應該是凍雨，換成 CSV", "凍雨"),
    ],
)
def test_a_correction_never_ends_the_conditions(query, subject, kind):
    roles = ["only"] if "CSV" in query else []
    reply = replied(query, IBIS, {}, kind=kind, topic=subject, roles=roles)
    assert (reply.kind, reply.topic) == ("refine", subject)


@pytest.mark.parametrize("kind", ["refine", REPLACE, "new_search"])
@pytest.mark.parametrize(
    ("query", "subject"),
    [
        ("應該是朱鷺的蛋，改找海龜", "海龜"),
        ("應該是朱鷺的蛋，改看海龜，只要 CSV", "海龜"),
        ("I meant ibis eggs, find turtles instead", "turtles"),
        ("It should be ibis eggs. Switch to turtles", "turtles"),
    ],
)
def test_a_switch_after_a_correction_ends_the_conditions(query, subject, kind):
    roles = ["only"] if "CSV" in query else []
    # The planner can copy the whole message.
    for topic in (subject,) if roles else (subject, query):
        reply = replied(query, IBIS, {}, kind=kind, topic=topic, roles=roles)
        assert (reply.kind, reply.topic) == ("new_search", subject)


@pytest.mark.parametrize(
    ("old", "query", "kind", "topic", "expected"),
    [
        (
            "bus stops",
            "no, I meant train stations",
            "replace",
            "train stations",
            "train stations",
        ),
        (
            "bus stops",
            "I meant train stations, not bus stops",
            "replace",
            "train stations",
            "train stations",
        ),
        (
            "bus stops",
            "typhoon tracks",
            "new_search",
            "typhoon tracks",
            "typhoon tracks",
        ),
        (
            "bus stops",
            "Only the sheltered ones",
            "refine",
            "sheltered",
            "bus stops sheltered",
        ),
        (
            "bus stops",
            "That's not what I wanted",
            "clarify",
            None,
            "bus stops",
        ),
        ("公車停靠點", "不是，我說的是火車站", "replace", "火車站", "火車站"),
        (
            "公車停靠點",
            "我要找火車站，不是公車停靠點",
            "replace",
            "火車站",
            "火車站",
        ),
        ("公車停靠點", "颱風路徑", "new_search", "颱風路徑", "颱風路徑"),
        (
            "公車停靠點",
            "只看有遮雨棚的",
            "refine",
            "有遮雨棚",
            "公車停靠點 有遮雨棚",
        ),
        ("公車停靠點", "這不是我要的", "clarify", None, "公車停靠點"),
    ],
)
def test_subject_changes_with_filters_in_force(
    old, query, kind, topic, expected
):
    before = SearchState(
        topic=old,
        place="prefer:67000",
        time={"start": "2023", "end": "2023"},
        formats={"include": ["CSV"]},
    )
    reply = replied(query, before, {}, kind=kind, topic=topic, roles={})
    applied = apply_roles(before, (), reply.roles, reply.topic, reply.kind)
    base = SearchState() if kind == "new_search" else before
    assert applied.state == base.updated({"topic": expected})
    assert applied.needs_topic == (kind == "clarify")


def test_a_correction_may_name_a_part_of_the_subject_in_force():
    """Otherwise it would end the conditions as well."""
    state = SearchState(topic="night heron nests")
    query = "sorry, I meant egrets, not night herons"
    reply = replied(query, state, {}, kind=REPLACE, roles={}, topic="egrets")
    assert (reply.kind, reply.topic) == ("refine", "egrets")


@pytest.mark.parametrize(
    ("old", "topic", "kept"),
    [
        # "air" is too short to say that both are about the same.
        ("air quality", "air pollution", False),
        ("wind speed", "wind direction", True),
    ],
)
def test_a_short_shared_word_does_not_keep_the_filters(old, topic, kept):
    state = IBIS.updated({"topic": old})
    reply = replied(topic, state, {}, kind=REPLACE, roles={}, topic=topic)
    applied = apply_roles(state, (), reply.roles, reply.topic, reply.kind)
    before = state if kept else SearchState()
    assert applied.state == before.updated({"topic": topic})
