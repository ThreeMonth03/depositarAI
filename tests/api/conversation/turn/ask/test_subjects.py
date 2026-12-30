"""Check which words can become a subject and how refinements grow."""

import pytest

from depositarai.api.conversation.turn.ask import REPLACE
from depositarai.api.conversation.turn.reply import Reading
from depositarai.api.conversation.turn.topic_text import linked_subject
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.query import MAX_QUERY_CHARS

from .fixtures import IBIS, replied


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
        ("river in CSV", "river gauges", True),
        ("river in CSV", "river gauges monthly", False),
        ("weather in CSV", "rainfall records", False),
    ],
)
def test_a_topic_comes_from_the_message_or_the_search(query, topic, sourced):
    shown = {1: "Weather", 2: "氣象觀測站"}
    reply = {"kind": "new_search", "roles": ["only"], "record": None}
    read = replied(query, shown=shown, topic=topic, **reply)
    assert read.foreign_topic != sourced
    assert (read.topic == topic) == sourced


def test_a_shown_title_is_no_topic_for_a_similar_subject():
    """Elsewhere, one new character can be a synonym: 鯨群, 鯨魚群."""
    shown = {1: "藍鯨聲紋", 2: "鯨魚群的歌聲"}
    reply = {"kind": "new_search", "roles": [], "record": None}
    read = replied("找白鯨聲紋", IBIS, shown, topic="藍鯨聲紋", **reply)
    assert (read.foreign_topic, read.topic) == (True, "找白鯨聲紋")
    for query, topic in (("找鯨群", "鯨魚群"), ("找藍鯨聲紋", "藍鯨聲紋")):
        read = replied(query, IBIS, shown, topic=topic, **reply)
        assert not read.foreign_topic
        assert read.topic == topic


@pytest.mark.parametrize(
    ("query", "kind", "roles", "topic"),
    [
        # 只要冬天的 names no subject, so the one in force stays.
        ("只要冬天飛來的，CSV", "refine", ["only"], "朱鷺 只要冬天飛來的"),
        (
            "only the wintering ones",
            "refine",
            [],
            "朱鷺 only the wintering ones",
        ),
        (
            "想看冬天的水獺，CSV 或 ODS",
            "new_search",
            ["only"] * 2,
            "想看冬天的水獺",
        ),
        # A phrase that is part of a name is no condition.
        ("ODS lesson plans", "new_search", ["topic"], "ODS lesson plans"),
        # A message with only conditions keeps the roles of the planner.
        ("只要 CSV", "refine", ["only"], None),
        # Without a word of its own, the message changes nothing.
        ("再找找看", "refine", [], None),
        # A correction brings the whole subject.
        ("不是朱鷺，是黑面琵鷺", REPLACE, [], "不是朱鷺，是黑面琵鷺"),
        ("再找找看", "new_search", [], None),
        # A clause that says nothing without its condition goes too.
        ("改找水獺，只要 CSV", "new_search", ["only"], "水獺"),
        ("find otters, but only CSV", "new_search", ["only"], "find otters"),
    ],
)
def test_the_message_is_the_topic_after_one_from_a_title(
    query, kind, roles, topic
):
    title = "度冬族群同步普查"
    reply = {"kind": kind, "roles": roles, "record": None}
    assert replied(query, IBIS, {1: title}, topic=title, **reply).foreign_topic
    own_words = Reading(own_topic=True)
    # Without titles, the planner may name only the old subject.
    for planned in (title, IBIS.topic, query):
        read = replied(
            query, IBIS, {1: title}, reading=own_words, topic=planned, **reply
        )
        expected = "refine" if kind == REPLACE else kind
        assert (read.kind, read.topic) == (expected, topic)
        assert [*read.roles.values()] == roles


@pytest.mark.parametrize(
    ("subject", "words", "joined"),
    [
        ("朱鷺", "巢位", "朱鷺 巢位"),
        ("ibis", "breeding success", "ibis breeding success"),
        # The planner may repeat the subject.
        ("朱鷺", "朱鷺的巢位", "朱鷺的巢位"),
        ("terraces", "stone terrace walls", "stone terrace walls"),
        # Some of its words are not the subject.
        ("河川水質", "水庫", "河川水質 水庫"),
        ("forest fires", "forest age", "forest fires forest age"),
        # Nothing new keeps the subject.
        ("朱鷺的巢位", "巢位", None),
        ("ibis nests", "nest", None),
        ("oak", "oaks", None),
        # So does nothing at all.
        ("朱鷺", None, None),
    ],
)
def test_a_refinement_adds_its_words_to_the_subject(subject, words, joined):
    state = SearchState(topic=subject)
    roles = {"1": "only"}
    query = f"{words or ''} CSV"
    reply = replied(query, state, {}, kind="refine", roles=roles, topic=words)
    assert (reply.kind, reply.topic) == ("refine", joined)


def test_a_list_of_conditions_gets_its_first_subject():
    """Without a subject in force, the words are the whole subject."""
    state = SearchState.model_validate(
        {"browse": True, "formats": {"include": ["CSV"]}}
    )
    reply = replied("巢位", state, {}, kind="refine", roles={}, topic="巢位")
    assert (reply.kind, reply.topic) == ("refine", "巢位")


def test_many_refinements_stop_at_the_longest_search():
    """The subject then stays, because a longer one would fail the turn."""
    state = SearchState(topic="朱鷺")
    for number in range(100, 160):
        words = f"第{number}種巢材的重量"
        reply = replied(words, state, {}, kind="refine", roles={}, topic=words)
        if reply.topic is None:
            break
        state = SearchState(topic=reply.topic)
        assert state.topic.endswith(words)
    assert reply.topic is None
    assert MAX_QUERY_CHARS - 20 < len(state.topic) <= MAX_QUERY_CHARS


@pytest.mark.parametrize(
    "subject",
    [
        "And Quiet Flows the Don",
        "And the Band Played On",
        "Not PM2.5 but ozone",
        "data centres",
        "time series of rainfall",
        "change detection",
        "那瑪夏區",
        "再生水",
        "還我河山",
        "也門",
        "能源",
        "用電量",
        "都市計畫",
    ],
)
def test_a_subject_keeps_its_first_word(subject):
    assert linked_subject(subject) == subject


@pytest.mark.parametrize("subject", ["那瑪夏區", "那些步道", "水獺"])
def test_only_a_linking_word_leaves_a_question(subject):
    assert linked_subject(f"{subject}呢") == subject


def test_a_label_can_introduce_a_new_subject():
    reply = replied(
        "Unrelated: glaciers",
        IBIS,
        kind=REPLACE,
        topic="glaciers",
        record=None,
        roles=[],
    )
    assert reply.kind == "new_search"


@pytest.mark.parametrize(
    ("kind", "topic", "expected"),
    [
        ("record_question", None, "record_question"),
        ("record_question", "橋梁", "record_question"),
        ("clarify", None, "clarify"),
        ("refine", None, "refine"),
        ("new_search", None, "new_search"),
        (REPLACE, None, "refine"),
    ],
)
def test_leftover_words_do_not_decide_the_kind(kind, topic, expected):
    query = "臺南 2021 年的橋梁資料"
    reply = replied(
        query,
        IBIS,
        kind=kind,
        topic=topic,
        record=None,
        roles=["include", "include"],
    )
    assert reply.kind == expected
    assert reply.topic is None
