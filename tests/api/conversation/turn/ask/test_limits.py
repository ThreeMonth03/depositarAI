"""Follow the answer for each limit in force to the search that it leaves."""

import pytest

from depositarai.api.conversation.turn.ask import (
    REPLACE,
    planner_request,
    reply_schema,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState

from .fixtures import commit_reply, replied

TIDES = SearchState.model_validate(
    {
        "topic": "tides",
        "time": {"start": "2019", "end": "2019"},
        "formats": {"include": ["CSV"]},
        "place": "county:63000",
        "publisher": {"include": ["Moon Lab"]},
    }
)
NAMES = {
    "period": "time",
    "file format": "formats",
    "place": "place",
    "dataset publisher": "publisher",
}
MAP = TIDES.with_place(
    "bbox:121.0000000,24.0000000,122.0000000,25.0000000", source="map"
)


def asked(query, state=TIDES):
    schema = reply_schema(state, read_mentions(query), {}, query=query)
    fields = schema.get("properties", {})
    return fields.get("limits", {}).get("required", [])


def searched(query, removed, state=TIDES, **reply):
    """Remove these limits and keep each other one that has an answer."""
    limits = dict.fromkeys(asked(query, state), "keep")
    assert limits.keys() >= {*removed}
    limits |= dict.fromkeys(removed, "remove")
    reply = {"kind": "refine", "topic": None, "roles": []} | reply
    return commit_reply(query, state, limits=limits, **reply).state


@pytest.mark.parametrize("state", [TIDES, MAP], ids=["name", "map"])
@pytest.mark.parametrize(
    ("query", "removed"),
    [
        ("Take the dates out of the equation", ["period"]),
        ("遠近隨緣", ["place"]),
        ("The location is up to you", ["place"]),
        ("誰出品的都收", ["dataset publisher"]),
        ("Let the years and the geography go", ["period", "place"]),
        ("Let the years, files, makers and geography go", [*NAMES]),
        ("先別急著放寬", []),
    ],
)
def test_a_limit_ends_without_a_word_that_the_program_knows(
    query, removed, state
):
    left = state.with_place(None) if "place" in removed else state
    ended = [NAMES[name] for name in removed if name != "place"]
    assert searched(query, removed, state) == left.updated(
        dict.fromkeys(ended)
    )


def test_the_answer_for_a_replaced_limit_does_not_matter():
    """2022 takes the place of 2019, whatever the planner calls that."""
    state = SearchState(topic="tides", time=TIDES.time, formats=TIDES.formats)
    query = "只要 2022 年，格式隨緣"
    for removed in (["file format"], ["file format", "period"]):
        left = searched(query, removed, state, roles=["include"])
        assert left == SearchState.model_validate(
            {"topic": "tides", "time": {"start": "2022", "end": "2022"}}
        )


def test_a_lunar_date_ends_and_stays_like_a_period():
    date = {"calendar": "lunar", "text": "農曆三月"}
    state = SearchState.model_validate(
        {"topic": "tides", "unapplied_time": date}
    )
    left = searched("Cover the whole timeline", ["period"], state)
    assert left == SearchState(topic="tides")
    reply = {"kind": "new_search", "topic": "eels"}
    left = searched("Change the topic to eels", [], state, **reply)
    assert left == state.updated({"topic": "eels"})


@pytest.mark.parametrize(
    ("query", "settled"),
    [
        ("until 2022, please, for my thesis", []),
        ("改找海流，年份不限", ["period"]),
        ("改找海流，地點照舊", ["place"]),
        ("年份不限，格式不限，for my thesis", ["period", "file format"]),
        ("Keep CSV, change to eels", ["file format"]),
        ("不要 PDF，論文要用的", ["file format"]),
        ("Not in 2019, for my thesis", ["period"]),
    ],
)
def test_a_phrase_without_a_new_value_settles_its_own_limit(query, settled):
    """A value such as 2022 can also be a part of the subject."""
    assert asked(query) == [name for name in NAMES if name not in settled]


@pytest.mark.parametrize(
    "query",
    [
        "PDF as well",
        "改成 2022 年",
        "2020, keep everything else",
        "只要2020年，其他不變",
        "其他條件不變",
        "請取消所有條件",
    ],
)
def test_nothing_is_asked_about_a_message_with_only_conditions(query):
    assert not asked(query)


OTTERS = {"kind": REPLACE, "topic": "水獺"}
PDF = {"include": ["PDF"]}


@pytest.mark.parametrize(
    ("query", "removed", "reply", "changes"),
    [
        ("年代隨緣，其他條件不變", ["period"], {}, {"time": None}),
        ("Let the years go, keep the rest", ["period"], {}, {"time": None}),
        (
            "換成水獺，年代隨緣，其他條件不變",
            ["period"],
            OTTERS,
            {"topic": "水獺", "time": None},
        ),
        # Another condition leaves the words for the period unread.
        (
            "只看 PDF，年代隨緣，其他條件不變",
            ["period"],
            {"roles": ["only"]},
            {"formats": PDF, "time": None},
        ),
        # These answers contradict the message.
        ("年代隨緣，其他條件不變", NAMES, {}, {}),
        ("換成水獺，其他條件不變", NAMES, OTTERS, {"topic": "水獺"}),
        ("換成水獺，其他條件不變", ["period"], OTTERS, {"topic": "水獺"}),
        ("改成 PDF，謝謝", NAMES, {"roles": ["only"]}, {"formats": PDF}),
    ],
)
def test_the_rest_stays_when_other_words_end_a_limit(
    query, removed, reply, changes
):
    assert searched(query, removed, **reply) == TIDES.updated(changes)


@pytest.mark.parametrize(
    ("query", "reply", "ends"),
    [
        ("年代隨緣，其他條件不變", {}, True),
        ("年代隨緣，其他條件不變", {"kind": REPLACE, "topic": "tides"}, True),
        ("只看 PDF，年代隨緣，其他條件不變", {"roles": ["only"]}, True),
        ("只看 PDF，不看年份，格式隨緣", {"roles": ["only"]}, True),
        ("換成水獺，年代隨緣，其他條件不變", OTTERS, True),
        # The subject is what changes.
        ("換成水獺，其他條件不變", OTTERS, False),
    ],
)
def test_a_sole_limit_ends_only_if_nothing_else_changes(query, reply, ends):
    state = SearchState(topic="tides", time=TIDES.time)
    left = searched(query, ["period"], state, **reply)
    assert left.time == (None if ends else TIDES.time)


@pytest.mark.parametrize(
    "state",
    [
        SearchState(),
        SearchState(topic="tides"),
        # The first search is still to come.
        SearchState().with_place(MAP.place, source="map"),
    ],
)
def test_nothing_is_asked_without_a_limit_of_a_search(state):
    assert not asked("Take the dates out of the equation", state)
    assert not planner_request("dunes", state, (), {}).limits


@pytest.mark.parametrize(
    ("query", "topic", "year"),
    [
        ("Change the topic to eels, in 2023", "eels", "2023"),
        ("主題改成海龜，2022年", "海龜", "2022"),
    ],
)
def test_a_new_search_keeps_the_limits_that_stay(query, topic, year):
    """The period has a role, so the answer for it doesn't count."""
    for removed in (["file format"], ["file format", "period"]):
        found = searched(
            query, removed, kind="new_search", topic=topic, roles=["include"]
        )
        period = {"start": year, "end": year}
        assert found == TIDES.updated(
            {"topic": topic, "time": period, "formats": None}
        )


@pytest.mark.parametrize("removed", [[], ["period"], NAMES])
@pytest.mark.parametrize("kind", [REPLACE, "new_search"])
def test_a_wrong_kind_means_the_same_with_any_answer(kind, removed):
    """A program corrects the kind, and 改找 ends the search in force."""
    reply = {"kind": kind, "topic": "空氣品質"}
    found = searched("改找空氣品質", removed, **reply)
    assert found == SearchState(topic="空氣品質")


def test_the_kind_alone_decides_when_the_limits_only_repeat_it():
    """A program corrects a replacement that starts another search."""
    reply = {"topic": "eels", "roles": ["include"]}
    query = "Change the topic to eels, in 2023"
    eels = {"topic": "eels", "time": {"start": "2023", "end": "2023"}}
    left = searched(query, [], kind=REPLACE, **reply)
    assert left == SearchState.model_validate(eels)
    left = searched(query, [], kind="new_search", **reply)
    assert left == TIDES.updated(eels)


def test_a_new_search_without_a_subject_ends_no_single_limit():
    """Then lifts would make it a refinement of the search in force."""
    limits = dict.fromkeys(NAMES, "remove")
    reply = {"kind": "new_search", "topic": None, "limits": limits}
    found = replied("Something else, please", TIDES, {}, roles=[], **reply)
    assert (found.kind, found.limits) == ("new_search", {})


def test_a_new_search_always_leaves_the_drawn_area():
    reply = {"kind": "new_search", "topic": "dunes"}
    query = "Now something else: dunes"
    dunes = SearchState(topic="dunes")
    assert searched(query, NAMES, **reply) == dunes
    left = searched(query, NAMES, MAP, **reply)
    assert left == dunes.with_place(MAP.place, source="map")
    others = [name for name in NAMES if name != "file format"]
    left = searched(query, others, MAP, **reply)
    assert left.formats == MAP.formats
    assert left.place == MAP.place


@pytest.mark.parametrize(
    ("query", "topic", "field", "value"),
    [
        ("The novel 1984, let the years go", "novel 1984", "period", None),
        ("CC BY 的歷史，授權隨緣", "CC BY 的歷史", "dataset licence", None),
        # The role of a condition counts instead.
        ("In 1984, let the files go", None, "period", "1984"),
    ],
)
def test_a_value_in_the_subject_leaves_its_limit_open(
    query, topic, field, value
):
    state = TIDES.updated({"licence": {"include": ["open"]}})
    role = "include" if value else "topic"
    kind = REPLACE if topic else "refine"
    found = searched(
        query, [field], state, kind=kind, topic=topic, roles=[role]
    )
    name = "licence" if "licence" in field else "time"
    left = value and {"start": value, "end": value}
    assert found == state.updated({"topic": topic or "tides", name: left})


@pytest.mark.parametrize("removed", [[], NAMES, ["period"]])
@pytest.mark.parametrize(
    ("query", "reply", "topic"),
    [
        ("Drop every filter, my friend", {}, "tides"),
        ("請取消所有條件，謝謝", {}, "tides"),
        (
            "Drop every filter, my friend, and find dunes",
            {"kind": "new_search", "topic": "dunes"},
            "dunes",
        ),
    ],
)
def test_no_answer_makes_an_exception_from_the_end_of_all(
    query, reply, topic, removed
):
    left = searched(query, removed, roles=["remove"], **reply)
    assert left == SearchState(topic=topic)


@pytest.mark.parametrize(
    ("query", "reply", "topic"),
    [
        ("Cast the net farther", {}, "coastal erosion"),
        (
            "Cast the net farther, with maps",
            {"topic": "maps"},
            "coastal erosion maps",
        ),
        (
            'Same files, but "Yilan water quality"',
            {"kind": "new_search", "topic": "Yilan water quality"},
            "Yilan water quality",
        ),
    ],
)
def test_the_name_of_the_area_ends_with_it(query, reply, topic):
    left = SearchState(topic=topic, formats={"include": ["CSV"]})
    state = left.with_place("prefer:10002").updated(
        {"topic": "Yilan County coastal erosion"}
    )
    assert searched(query, ["place"], state, **reply) == left


@pytest.mark.parametrize(
    "limits",
    [
        {},
        {"period": "remove"},
        dict.fromkeys(NAMES, "include"),
        dict.fromkeys([*NAMES, "subject"], "keep"),
    ],
)
def test_each_limit_needs_one_answer(limits):
    reply = {"kind": "refine", "topic": None, "roles": []}
    with pytest.raises(ValueError, match="schema"):
        replied("時間放寬", TIDES, {}, limits=limits, **reply)
