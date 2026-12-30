"""Keep the names that belong to the subject of a search."""

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mention_parts import Mention
from depositarai.api.conversation.turn.subjects import (
    without_area,
    without_open_names,
)
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.notice_codes import NoticeText
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.applied import (
    HUALIEN,
    IBIS,
    YILAN,
    conditions,
    run,
)
from tests.support.dataset_fixtures import searched_as_text


@pytest.mark.parametrize(
    ("query", "roles", "topic", "searched", "notice"),
    [
        ("花蓮或台東", ["include"] * 2, None, "花蓮 台東 朱鷺", "花蓮、台東"),
        ("桃竹苗", ["include"], None, "桃竹苗 朱鷺", "桃竹苗"),
        ("南部附近", ["near"], None, "南部 朱鷺", "南部"),
        ("換成日本的", ["include"], None, "日本 朱鷺", "日本"),
        ("只看日本", ["include"], None, "日本 朱鷺", "日本"),
        ("only in Japan", ["include"], None, "Japan 朱鷺", "Japan"),
        ("只看東北部", ["include"], None, "東北部 朱鷺", "東北部"),
        (
            "日本和花蓮的水獺",
            ["include"] * 2,
            "水獺",
            "日本 花蓮 水獺",
            "日本、花蓮",
        ),
        ("Japan 的水獺", ["include"], "Japan 水獺", "Japan 水獺", "Japan"),
    ],
)
def test_a_place_that_no_filter_holds_is_looked_up_in_the_text(
    query, roles, topic, searched, notice
):
    applied = run(query, roles, topic, state=IBIS)
    assert applied.state.topic == searched
    assert applied.state.place is None
    assert applied.state.time == SearchState.model_validate(IBIS).time
    assert {*applied.placed.values()} == {"text"}
    assert applied.notices == (searched_as_text(*notice.split("、")),)


@pytest.mark.parametrize(
    ("name", "query", "topic", "area", "count"),
    [
        ("中正區", "中正區附近的道路", "道路", "near:10017010", 2),
        ("中正區", "中正區附近學校", "學校", "prefer:63000050", 2),
        ("東區", "只要東區的道路", "道路", "county:67000320", 4),
        ("新竹", "新竹的道路", "道路", "prefer:10004", 2),
        ("東沙島", "東沙島附近的道路", "道路", "near:64000100", 2),
        ("東沙島", "roads near 東沙島", "roads", "near:09007040", 2),
        ("新社區", "新社區的道路", "道路", "prefer:66000190", 5),
    ],
)
def test_place_choices_keep_the_original_intent(
    name, query, topic, area, count
):
    first = run(query, ["include"], topic, state=IBIS)
    assert name in first.state.topic
    (notice,) = first.notices
    assert isinstance(notice, NoticeText)
    (item,) = notice.items
    assert item["code"] == "ambiguous_place"
    codes = item["params"]["codes"]
    assert isinstance(codes, list)
    assert len(codes) == count
    code = area.split(":")[1]
    assert code in codes
    value = {"group": "place_choice", "name": name, "code": code}
    edit = {"op": "add", "value": value}
    request = ConditionEditRequest.model_validate(
        {"state": first.state, "edit": edit}
    )
    state = request.plan().apply(first.state)
    assert state.place == area
    expected = f"{name} {topic}" if name == "東沙島" else topic
    assert state.topic == expected
    assert state.time == first.state.time
    assert state.formats == first.state.formats
    assert not state.has_map_area
    assert "place_choices" not in state.model_dump()
    with pytest.raises(ValueError):
        ConditionEditRequest.model_validate({"state": state, "edit": edit})


def _add(state, **value):
    edit = {"op": "add", "value": value}
    return ConditionEditRequest(state=state, edit=edit).plan().apply(state)


def test_another_filter_keeps_the_open_place_choice():
    first = run("中正區附近的道路", ["include"], "道路", "new_search").state
    button = _add(first, group="formats_include", values=["CSV"], mode="any")
    message = run("只要 CSV", ["include"], state=first)
    assert button.place_choices == first.place_choices
    assert message.state == button
    assert "中正區" in message.notices[0]
    for changed in (button, message.state):
        chosen = _add(
            changed, group="place_choice", name="中正區", code="63000050"
        )
        assert chosen.place == "near:63000050"
        assert chosen.formats == button.formats
    assert not run("換成河川", [], "河川", state=first).state.place_choices


def test_choosing_one_place_keeps_the_other_question():
    first = run(
        "中正區和大安區的道路", ["include", "include"], "道路", "new_search"
    ).state
    second = without_open_names(
        _add(first, group="place_choice", name="中正區", code="63000050")
    )
    assert list(second.place_choices) == ["大安區"]
    third = _add(second, group="place_choice", name="大安區", code="63000030")
    assert third.topic == "道路"
    assert third.place == "prefer:63000030"
    assert not third.place_choices


def test_the_next_place_replaces_the_one_in_the_text():
    first = run("換成日本的", ["include"], state=IBIS).state
    second = run("嘉義的呢", ["include"], state=first)
    assert second.state.topic == "嘉義 朱鷺"
    assert second.notices == ("嘉義可指嘉義縣、嘉義市。請選擇你指的地點。",)
    county = run("那花蓮呢", ["include"], state=second.state)
    assert (county.state.topic, county.state.place) == (
        "朱鷺",
        f"prefer:{HUALIEN}",
    )
    browsed = run("那花蓮呢", ["include"], state={"topic": "日本"}).state
    assert browsed.browse and browsed.place == f"county:{HUALIEN}"


@pytest.mark.parametrize(
    ("query", "roles", "expected"),
    [
        ("《2006年植被圖》", ["topic"], "《2006年植被圖》"),
        # The planner copied a condition that the state already holds.
        ("2016年以後的朱鷺", ["include"], "朱鷺"),
        ("CSV 格式的朱鷺", ["include"], "朱鷺"),
        ("花蓮附近的朱鷺", ["near"], "朱鷺"),
        ("ibis near Hualien", ["near"], "ibis"),
        ("ibis since 2016", ["include"], "ibis"),
        ("ibis in Hualien", ["include"], "ibis"),
        ("ibis, 2016, CSV only", ["include"] * 2, "ibis"),
        ("ibis, CSV files only", ["only"], "ibis"),
        ("ibis, Hualien only", ["include"], "ibis"),
        ("ibis, 2016 only", ["include"], "ibis"),
        # The place is a condition and also begins a longer name.
        ("宜蘭河的朱鷺", ["include"], "宜蘭河的朱鷺"),
        ("Hualien River ibis", ["include"], "Hualien River ibis"),
    ],
)
def test_topic_keeps_only_its_own_phrases(query, roles, expected):
    """The planner gives the whole message back as the subject."""
    applied = run(query, roles, query, "new_search")
    assert applied.state.topic == expected
    named = [searched_as_text("2006年")] if roles == ["topic"] else []
    assert [*applied.notices] == named


def test_a_copied_subject_can_omit_the_comma():
    applied = run(
        "CSV files, ibis", ["include"], "CSV files ibis", "new_search"
    )
    assert applied.state.topic == "ibis"
    assert not applied.notices


def test_condition_inside_a_kept_title_stays_in_the_title():
    title = "《2006年植被圖》"
    for query, roles in (
        (f"2006年的{title}", ["include", "topic"]),
        (f"{title}，2006年的", ["topic", "include"]),
        (f"{title}，2006年的", ["unsure", "include"]),
    ):
        applied = run(query, roles, title, "new_search")
        assert conditions(applied.state) == {"time": "2006/2006"}
        assert applied.state.topic == title


@pytest.mark.parametrize(
    ("topic", "expected", "placed"),
    [
        ("2004到2009年 朱鷺", "朱鷺", "notice"),
        ("2004到2009年 2009年朱鷺圖", "2009年朱鷺圖", "topic"),
    ],
)
def test_unused_range_leaves_the_topic_with_the_date_in_it(
    topic, expected, placed
):
    mentions = (
        Mention("time", "2004到2009年", ("2004", "2009")),
        Mention("time", "2009年", ("2009", "2009")),
    )
    roles = {"1": "unsure", "2": "topic"}
    applied = apply_roles(SearchState(), mentions, roles, topic, "new_search")
    assert applied.state.topic == expected
    assert applied.placed == {"1": "notice", "2": placed}


@pytest.mark.parametrize(
    ("topic", "expected"),
    [("宜蘭朱鷺", "朱鷺"), ("宜蘭朱鷺保育站", "宜蘭朱鷺保育站")],
)
def test_a_place_beside_the_subject_in_force_leaves_the_topic(topic, expected):
    """A later change of place would otherwise keep the old one there."""
    applied = run("那宜蘭呢", ["include"], topic, state={"topic": "朱鷺"})
    assert applied.state.topic == expected
    assert applied.state.place == f"prefer:{YILAN}"


def test_topic_role_keeps_an_unquoted_title_whole():
    title = "2006年植被圖"
    query = f"2006年的資料，圖名是{title}"
    applied = run(query, ["include", "topic"], title, "new_search")
    assert conditions(applied.state) == {"time": "2006/2006"}
    assert applied.state.topic == title


@pytest.mark.parametrize("kind", ["new_search", "refine"])
def test_search_without_subject_or_condition_asks_for_one(kind):
    applied = run("不限時間", ["remove"], None, kind)
    assert applied.state == SearchState()
    assert applied.needs_topic
    assert applied.placed == {"1": "notice"}


@pytest.mark.parametrize(
    ("topic", "area", "left"),
    [
        ("花蓮 潮間帶", f"county:{HUALIEN}", "潮間帶"),
        ("花蓮縣潮間帶", f"near:{HUALIEN}", "潮間帶"),
        ("tidal pools in Hualien", f"prefer:{HUALIEN}", "tidal pools"),
        # Another place is no part of the area that ends.
        ("花蓮 潮間帶", f"county:{YILAN}", "花蓮 潮間帶"),
        # The name of a harbour or of a river is one name.
        ("花蓮港", f"county:{HUALIEN}", "花蓮港"),
        ("花蓮溪流域魚類", f"prefer:{HUALIEN}", "花蓮溪流域魚類"),
        ("宜蘭河水質", f"county:{YILAN}", "宜蘭河水質"),
        ("宜蘭車站人流", f"county:{YILAN}", "宜蘭車站人流"),
        (
            "Hualien River basin fish",
            f"prefer:{HUALIEN}",
            ("Hualien River basin fish"),
        ),
        ("Yilan zoo visitors", f"county:{YILAN}", "Yilan zoo visitors"),
        ("宜蘭河川水質", f"county:{YILAN}", "河川水質"),
        ("花蓮縣山崩潛勢", f"prefer:{HUALIEN}", "山崩潛勢"),
        ("Yilan County river levels", f"county:{YILAN}", "river levels"),
        ("花蓮", f"county:{HUALIEN}", ""),
        ("", f"county:{HUALIEN}", ""),
    ],
)
def test_the_subject_loses_the_area_that_ends(topic, area, left):
    assert without_area(topic, area) == left


def test_a_named_place_stays_in_the_subject():
    area = f"county:{HUALIEN}"
    assert without_area("花蓮 潮間帶", area, ("花蓮",)) == "花蓮 潮間帶"


@pytest.mark.parametrize(
    ("topic", "left"),
    [
        ("雲林溪與花蓮港的船班", "雲林溪與花蓮港的船班"),
        ("臺中港和花蓮港的船班", "臺中港和花蓮港的船班"),
        ("Yilan River and Hualien Harbor ferries", None),
    ],
)
def test_a_topic_can_name_several_features(topic, left):
    for area in (f"prefer:{HUALIEN}", f"county:{YILAN}", None):
        assert without_area(topic, area) == (left or topic)
