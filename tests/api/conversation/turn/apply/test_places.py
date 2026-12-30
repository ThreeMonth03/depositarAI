"""Check area names, map selections and references to nearby places."""

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.applied import IBIS, YILAN, run
from tests.api.conversation.fixtures.mentions import CLOCK
from tests.support.dataset_fixtures import searched_as_text


@pytest.mark.parametrize(
    ("query", "roles", "place"),
    [
        ("只看宜蘭（Yilan）", ["include", "include"], f"county:{YILAN}"),
        # The planner may mark only one of the names.
        ("只看宜蘭（Yilan）", ["include", "unsure"], f"county:{YILAN}"),
        ("只看宜蘭（Yilan）", ["unsure", "include"], f"county:{YILAN}"),
        ("only Yilan (宜蘭縣)", ["include", "include"], f"county:{YILAN}"),
        ("宜蘭（Yilan）", ["include", "unsure"], f"prefer:{YILAN}"),
        ("宜蘭（Yilan）附近", ["unsure", "near"], f"near:{YILAN}"),
        ("宜蘭（Yilan）附近", ["include", "near"], f"near:{YILAN}"),
    ],
)
def test_two_names_of_one_area_count_as_one(query, roles, place):
    applied = run(query, roles, "朱鷺", "new_search")
    assert (applied.state.place, applied.state.topic) == (place, "朱鷺")
    assert applied.notices == ()
    assert set(applied.placed.values()) == {"state"}


@pytest.mark.parametrize(
    ("query", "roles", "notice"),
    [
        (
            "不要宜蘭，要 Yilan",
            ["unsure", "include"],
            "目前無法排除地區，結果可能包含宜蘭。",
        ),
        (
            "不是不要宜蘭，要 Yilan",
            ["unsure", "include"],
            "未套用的條件：宜蘭。",
        ),
        # Nobody asked to exclude the surroundings.
        (
            "宜蘭附近，不要 Yilan",
            ["unsure", "exclude"],
            "未套用的條件：宜蘭。",
        ),
    ],
)
def test_a_name_gets_no_role_against_its_wording(query, roles, notice):
    applied = run(query, roles, "朱鷺", "new_search")
    assert applied.placed["1"] == "notice"
    assert applied.notices[0] == notice
    wanted = f"prefer:{YILAN}" if roles[1] == "include" else None
    assert applied.state.place == wanted


def test_two_areas_do_not_count_as_one():
    applied = run("只看宜蘭（Hualien）", ["include"] * 2, state=IBIS)
    assert applied.state.topic == "宜蘭 Hualien 朱鷺"
    assert applied.notices == (searched_as_text("宜蘭", "Hualien"),)


def test_a_drawn_area_outranks_a_place_without_a_filter():
    drawn = {
        **IBIS,
        "place": "bbox:121.0000000,24.0000000,122.0000000,25.0000000",
        "place_source": "map",
    }
    applied = run("日本的", ["include"], state=drawn)
    assert applied.state == SearchState.model_validate(drawn)
    assert applied.notices == ("未套用的條件：日本。",)


def test_nearby_needs_a_town_or_county_in_force():
    for state in ({"topic": "朱鷺"}, {**IBIS, "place": "region:南部"}):
        applied = run("那附近呢", ["near"], state=state)
        assert applied.state == SearchState.model_validate(state)
        assert applied.notices == ("未套用的條件：附近。",)


@pytest.mark.parametrize(
    ("query", "phrase"),
    [
        ("第二筆附近的自行車道", "附近"),
        ("第一張卡片附近的步道", "附近"),
        ("bicycle routes near the second dataset", "near the second dataset"),
        ("Bicycle routes around the second site's area", "second site's"),
        ("schools around that dataset’s area", "around that dataset’s"),
        ("第二筆周邊的步道", "周邊"),
        ("安平周邊有什麼", "周邊"),
    ],
)
def test_near_something_else_is_not_near_the_area_in_force(query, phrase):
    for kind, topic in (("refine", None), ("new_search", "步道")):
        result = near(query, kind, topic)
        assert result.state.place in {None, f"prefer:{YILAN}"}
        assert phrase in "".join(result.notices)


@pytest.mark.parametrize(
    "query",
    [
        "那附近的步道",
        "想看附近的步道",
        "雨量資料，附近的",
        "這附近的步道",
        "想看那邊附近的步道",
        "這個地區附近的步道",
        "trails near there",
        "trails nearby",
        "trails near the area",
    ],
)
def test_near_nothing_named_is_near_the_area_in_force(query):
    for kind, topic in (("refine", None), ("new_search", "步道")):
        result = near(query, kind, topic)
        assert result.state.place == f"near:{YILAN}"
        assert result.notices == ()


@pytest.mark.parametrize("query", ["周邊商品", "想看周邊商品", "nearly done"])
def test_a_word_for_near_without_a_place_is_no_condition(query):
    assert read_mentions(query, CLOCK, None) == ()


def near(query, kind, topic):
    state = SearchState(topic="dune", place=f"prefer:{YILAN}")
    mentions = read_mentions(query, CLOCK, None)
    return apply_roles(state, mentions, {"1": "include"}, topic, kind)
