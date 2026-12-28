"""Commit typed roles, and account for every written condition once."""

import json
import re
from dataclasses import replace

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from depositarai.api.conversation import changes
from depositarai.api.conversation.commit import turn_notices
from depositarai.api.conversation.turn import apply, topic_text
from depositarai.api.conversation.turn.apply import (
    apply_roles,
    without_area,
    without_open_names,
)
from depositarai.api.conversation.turn.ask import Reading, read_reply
from depositarai.api.conversation.turn.mention_parts import (
    MAX_MENTIONS,
    Mention,
    numbered,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.period_mentions import committed_year
from depositarai.api.conversation.turn.roles import (
    KINDS,
    ROLES,
    SEARCH_KINDS,
    allowed_roles,
    keeps,
)
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.notice_codes import NoticeText
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.conditions.predicates import date_bounds
from tests.support.dataset_fixtures import searched_as_text

YILAN = "10002"
HUALIEN = "10015"
CHIAYI_COUNTY = "10010"
CHIAYI_CITY = "10020"

CLOCK = {
    "reference_time": "2025-06-18T09:00:00+08:00",
    "timezone": "Asia/Taipei",
}
IBIS = {
    "topic": "朱鷺",
    "time": {"start": "2004", "end": "2009"},
    "formats": {"mode": "any", "include": ["KML"], "exclude": ["PDF"]},
    "place": f"prefer:{YILAN}",
}


SIX = {"start": "2006", "end": "2006"}


@pytest.mark.parametrize(
    ("query", "topic", "signs"),
    [
        ("水鳥 -海鷗", "水鳥", ["-海鷗"]),
        ("birds -gulls", "birds gulls", ["-gulls"]),
        ("migrat*", "migrat*", ["migrat*"]),
        ("birds OR gulls", "birds gulls", ["OR"]),
        ("birds -PDF", "birds", []),
        ("birds format:csv OR format:pdf", "birds", []),
        ("birds format:csv OR format:pdf -gulls", "birds", ["-gulls"]),
        (
            "birds OR gulls -ducks migrat*",
            "birds",
            ["OR", "-ducks", "migrat*"],
        ),
        ("birds or gulls", "birds gulls", []),
        ("PM2.5 -", "PM2.5", []),
        ("T-26 tide gauge", "T-26 tide gauge", []),
        ("2015-2018", "birds", []),
        ('"birds OR gulls -ducks migrat*"', "birds", []),
        ("「水鳥 -海鷗」", "水鳥", []),
    ],
)
def test_dropped_topic_signs_share_one_notice(query, topic, signs):
    state = SearchState()
    mentions = read_mentions(query)
    roles = {
        key: item.cue or "include" for key, item in numbered(mentions).items()
    }
    applied = apply_roles(state, mentions, roles, topic, "new_search")
    notices = turn_notices(query, state, mentions, applied)
    assert len(notices) == bool(signs)
    for sign in signs:
        assert sign in notices[0]


@pytest.mark.parametrize(
    ("query", "topic", "roles", "rejected"),
    [
        (
            "water quality but not groundwater",
            "water quality",
            [],
            ["groundwater"],
        ),
        ("綜合所得稅扣除額", "所得稅", [], []),
        ("故障排除紀錄", "故障", [], []),
        ("除夕外出人次", "人次", [], []),
        ("除濕機外銷統計", "外銷", [], []),
        ("要不要戴口罩民調", "口罩", [], []),
        ("不含農藥的蔬菜", "蔬菜", [], []),
        (
            "not Taipei City Government",
            "reports",
            [],
            ["Taipei City Government"],
        ),
        ("鳥類，除了海鷗以外", "鳥類", [], ["海鷗"]),
        ("outside air temperature", "air temperature", [], []),
        (
            "not for profit organizations",
            "organizations",
            [],
            [],
        ),
        ("whether or not it rained", "rain", [], []),
        ("I am not sure, something about birds", "birds", [], []),
        ("birds, but do not leave out gulls", "birds", [], []),
        ("Accidents Without Injuries", "accidents without injuries", [], []),
        ("birds, not 'Do not feed gulls'", "birds", [], []),
        ("不要《海洋，不要漁業》", "海洋", [], []),
        ("birds, not gulls", "birds NOT GULLS", [], []),
        ("birds, without PDF and gulls", "birds", ["exclude"], []),
        ("颱風資料，不要降雨", "颱風", [], ["降雨"]),
        ("鳥類，不要燕子、麻雀", "鳥類", [], ["燕子、麻雀"]),
        ("tides not from Bay Lab", "tides", [], []),
        ("潮位，不要中央研究院的", "潮位", [], ["中央研究院"]),
        ("fish without PDF, excluding eels", "fish", ["exclude"], ["eels"]),
        ("魚類，不要 PDF，也不要鰻魚", "魚類", ["exclude"], ["鰻魚"]),
        ("birds except gulls, not ducks", "birds", [], ["ducks"]),
        ("birds but not gulls", "birds but not gulls", [], []),
        ("accidents without injuries", "accidents", [], []),
        (
            "accidents without injuries",
            "accidents without injuries",
            [],
            [],
        ),
        ("not only birds but also fish", "birds fish", [], []),
        ("除了降雨以外，也要風速", "降雨 風速", [], []),
        ("apart from rain, also wind", "rain wind", [], []),
        ("apart from rain also wind", "rain wind", [], []),
        ("not rain but wind", "wind", [], []),
        (
            "birds, except sparrows but including finches",
            "birds",
            [],
            ["sparrows"],
        ),
        ("鳥類，不要燕子，也要麻雀", "鳥類", [], ["燕子"]),
        ("birds, not gulls and not ducks", "birds", [], ["gulls", "ducks"]),
        ("birds, don't exclude gulls", "birds", [], []),
        ("鳥類，不要排除麻雀", "鳥類", [], []),
        ("鳥類，不要燕子也不要麻雀", "鳥類", [], ["燕子", "麻雀"]),
        ("birds not gulls, also ducks", "birds", [], []),
        ("鳥類，不要燕子了", "鳥類", [], []),
        ("tides, not Taipei", "tides", ["exclude"], []),
        ("潮位，不要 2020 年", "潮位", ["exclude"], ["excluded_period 2020"]),
        ("birds without PDF and CSV", "birds", ["exclude", "exclude"], []),
        ("birds, not gulls, CSV only", "birds", ["only"], ["gulls"]),
        ('"birds except gulls"', "birds except gulls", [], []),
        ("找《颱風資料，不要降雨》", "颱風資料", [], []),
        ("非營利組織", "非營利組織", [], []),
        ("birds without PDF", "birds", ["exclude"], []),
        ("Nova 5.0, not 4.2 builds", "Nova 5.0", [], []),
        ("Nova 5.0, not 4.x builds, not manuals", "Nova 5.0", [], ["manuals"]),
        ("鳥類，不要 CSV 了", "鳥類", ["exclude"], []),
        ("tides not published by Bay Lab", "tides", ["exclude"], []),
        ("潮位，不要臺南市政府發布的", "潮位", ["exclude"], []),
    ],
)
def test_only_written_unapplied_exclusions(query, topic, roles, rejected):
    state = SearchState()
    mentions = read_mentions(
        query, CLOCK, publisher_labels=["Bay Lab", "臺南市政府"]
    )
    assert len(mentions) == len(roles)
    plan = {str(n): role for n, role in enumerate(roles, 1)}
    applied = apply_roles(state, mentions, plan, topic, "new_search")
    notices = turn_notices(query, state, mentions, applied)
    assert omitted_labels(notices) == rejected


@pytest.mark.parametrize(
    "query",
    [
        "除了台北以外，也要高雄",
        "除了 2020 年以外，也要 2021 年",
        "apart from Taipei, also Hualien",
    ],
)
def test_an_addition_does_not_reject_the_first_condition(query):
    mentions = read_mentions(query, CLOCK)
    assert len(mentions) == 2
    assert mentions[0].cue != "exclude"


@pytest.mark.parametrize(
    ("query", "field", "value", "name"),
    [
        ("不要台北", "place", "county:63000", "台北"),
        ("不要 2020 年", "time", {"start": "2020", "end": "2020"}, "2020 年"),
    ],
)
def test_rejected_limit_can_come_back(query, field, value, name):
    applied = run(query, ["exclude"], state={"topic": "潮位", field: value})
    assert getattr(applied.state, field) is None
    assert applied.placed == {"1": "ended"}
    (notice,) = applied.notices
    assert notice.items[0]["params"] == {
        "labels": [{"kind": "excluded", "value": name}],
        "explanation": "unsupported",
    }
    assert f"已移除「{name}」的限制" in notice
    assert f"仍可能包含「{name}」" in notice


def test_a_correction_replaces_the_refused_topic():
    query = "I meant butterflies, not waterbirds"
    state = SearchState(topic="waterbirds")
    applied = apply_roles(state, (), {}, "butterflies", "new_search")
    assert not turn_notices(query, state, (), applied)


def test_a_refusal_before_a_location_keeps_the_location():
    applied = run(
        "rainfall without PDF in Taipei",
        ["exclude", "include"],
        "rainfall",
        "new_search",
    )
    assert applied.state.place == "prefer:63000"
    assert not applied.notices
    for query in (
        "not PDF in Taipei",
        "not about Taipei",
        "without rain Taipei",
    ):
        assert read_mentions(query)[-1].cue != "exclude"
    for query in ("not Taipei", "without Taipei"):
        assert read_mentions(query)[0].cue == "exclude"
    state = {"topic": "accidents", "place": "county:63000"}
    applied = run(
        "accidents without injuries in Taipei",
        ["include"],
        "accidents",
        state=state,
    )
    assert applied.state.place == "county:63000"
    assert not applied.notices


def test_a_replacement_can_still_show_the_refused_place():
    applied = run(
        "不要台北，改成台南",
        ["exclude", "include"],
        state={"topic": "潮位", "place": "county:63000"},
    )
    assert applied.state.place == "prefer:67000"
    assert applied.placed == {"1": "ended", "2": "state"}
    assert "仍可能包含「台北」" in applied.notices[0]
    applied = run("不要宜蘭，改看花蓮", ["exclude", "include"], state=IBIS)
    assert applied.state.place == f"prefer:{HUALIEN}"
    assert "仍可能包含「宜蘭」" in applied.notices[0]


def run(query, roles, topic=None, kind="refine", state=None):
    mentions = read_mentions(query, CLOCK)
    assert len(roles) == len(mentions), [m.text for m in mentions]
    numbered = {str(n): role for n, role in enumerate(roles, 1)}
    previous = SearchState.model_validate(state or {})
    return apply_roles(previous, mentions, numbered, topic, kind)


@pytest.mark.parametrize(
    ("query", "field", "value"),
    [
        ("no CC BY", "licence", "cc-by"),
        ("不要 CC BY", "licence", "cc-by"),
        ("no English", "language", "eng"),
        ("不要英文資料", "language", "eng"),
        ("no CSV", "formats", "CSV"),
        ("不用 PDF 了", "formats", "PDF"),
        ("不用 PDF 檔了", "formats", "PDF"),
        ("不用 PDF 了吧", "formats", "PDF"),
    ],
)
def test_refusal_cannot_lift_an_exclusion(query, field, value):
    state = SearchState.model_validate(
        {"topic": "birds", field: {"exclude": [value]}}
    )
    (mention,) = read_mentions(query, CLOCK)
    applied = run(query, ["remove"], state=state.model_dump())
    assert applied.state == state
    assert "remove" not in allowed_roles(mention, state)
    assert applied.notices


@pytest.mark.parametrize(
    "query",
    [
        "not filetype:pdf",
        "except filetype:pdf",
        "excluding format: PDF",
        "不要 格式:PDF",
        "-filetype:pdf",
        "格式:-PDF",
        "格式: -PDF",
    ],
)
def test_label_keeps_a_refusal(query):
    state = SearchState(topic="birds")
    (mention,) = read_mentions(query)
    assert allowed_roles(mention, state) == ("unsure", "exclude")
    applied = run(query, ["exclude"], state=state.model_dump())
    assert applied.state.formats
    assert applied.state.formats.exclude == ["PDF"]
    assert not applied.notices


@pytest.mark.parametrize(
    "query",
    [
        "雨量 不要 before:2014",
        "不要 before:2014 的鳥類",
        "birds excluding before:2014",
        "birds not before: 2014",
        "birds except after:2014",
    ],
)
def test_a_bound_cannot_reverse_a_refusal(query):
    (mention,) = read_mentions(query)
    assert allowed_roles(mention, SearchState()) == ("unsure", "exclude")
    applied = run(query, ["exclude"], "birds", "new_search")
    assert applied.state.time is None
    assert applied.placed == {"1": "notice"}
    assert "2014" in "".join(applied.notices)


@pytest.mark.parametrize(
    "query", ["rain not -PDF", "不要 -PDF", "not -filetype:pdf"]
)
def test_double_negative_sign_is_omitted(query):
    (mention,) = read_mentions(query)
    assert allowed_roles(mention, SearchState()) == ("unsure",)
    applied = run(query, ["unsure"], "rain", "new_search")
    assert applied.state.formats is None
    assert "pdf" in "".join(applied.notices).lower()


def test_a_refused_place_cannot_be_preferred():
    query = "水質 -台北"
    (mention,) = read_mentions(query)
    assert allowed_roles(mention, SearchState()) == ("unsure", "exclude")
    applied = run(query, ["exclude"], "水質", "new_search")
    assert applied.state == SearchState(topic="水質")
    assert "台北" in "".join(applied.notices)


@pytest.mark.parametrize(
    ("query", "roles"),
    [
        ("before:2014 OR after:2010", ["until", "from"]),
        ("after:2010 or before:2014", ["from", "until"]),
        ("before:2014 或 after:2010", ["until", "from"]),
    ],
)
def test_alternative_bounds_do_not_change_the_period(query, roles):
    applied = run(query, roles, state=IBIS)
    assert applied.state == SearchState.model_validate(IBIS)
    assert applied.placed == {"1": "notice", "2": "notice"}
    assert all(year in "".join(applied.notices) for year in ("2010", "2014"))


def test_conjunctive_bounds_still_set_both_ends():
    query = "before:2014 and after:2010"
    applied = run(query, ["until", "from"], state=IBIS)
    assert applied.state.time
    assert (applied.state.time.start, applied.state.time.end) == (
        "2010",
        "2014",
    )
    assert not applied.notices


@pytest.mark.parametrize(
    "query", ["不用 CSV 了，改 PDF", "不用 CSV 了，改成 PDF"]
)
def test_format_change_keeps_mixed_datasets(query):
    state = {"topic": "rain", "formats": {"include": ["CSV"]}}
    applied = run(query, ["remove", "only"], state=state)
    assert applied.state.formats
    assert applied.state.formats.include == ["PDF"]
    assert not applied.state.formats.exclude
    assert not applied.notices


def test_a_long_cancellation_lifts_both_limits_and_keeps_the_topic():
    query = "取消" + "格式和" * 13 + "年份"
    state = {
        "topic": "rain",
        "formats": {"include": ["CSV"]},
        "time": {"start": "2020", "end": "2020"},
    }
    mentions = read_mentions(query, CLOCK)
    assert {item.field for item in mentions} == {"time", "formats"}
    assert all(item.span == (0, len(query)) for item in mentions)
    assert run(query, ["remove"] * 2, state=state).state == SearchState(
        topic="rain"
    )


@pytest.mark.parametrize("query", ["不用 CSV 了，謝謝", "CSV 不用了，謝謝"])
def test_thanks_after_a_correction_still_lifts_the_required_format(query):
    state = {"topic": "rain", "formats": {"include": ["CSV"]}}
    applied = run(query, ["remove"], state=state)
    assert applied.state == SearchState(topic="rain")
    assert not applied.notices


def test_publisher_refusal_cannot_lift_an_exclusion():
    state = SearchState(topic="birds", publisher={"exclude": ["北岸台"]})
    mention = Mention("publisher", "北岸台", ("北岸台",), "undecided")
    applied = apply_roles(state, (mention,), {"1": "remove"}, None, "refine")
    assert applied.state == state
    assert "remove" not in allowed_roles(mention, state)
    assert applied.notices


def test_place_refusal_cannot_silently_lift_a_limit():
    state = SearchState(topic="birds", place=f"county:{YILAN}")
    applied = run("不要宜蘭", ["remove"], state=state.model_dump())
    assert applied.state == state
    assert applied.notices


@pytest.mark.parametrize(
    ("query", "extra"),
    [
        ("2012, winter, CSV", "winter"),
        ("2012, waterbirdsong, CSV", "waterbirdsong"),
        ("2012, WaterBirdSong, CSV", "WaterBirdSong"),
    ],
)
def test_only_the_unapplied_condition_is_named(query, extra):
    state = SearchState(topic="waterbirds")
    applied = run(query, ["include", "unsure"], state=state.model_dump())
    notices = turn_notices(query, state, read_mentions(query, CLOCK), applied)
    assert "CSV" in "".join(notices)
    assert extra not in "".join(notices)


@pytest.mark.parametrize(
    ("query", "label"),
    [
        ("tides not published by Bay Lab", "Bay Lab"),
        ("潮位，不要臺南市政府發布的", "臺南市政府"),
    ],
)
def test_a_publisher_refusal_cannot_become_an_inclusion(query, label):
    found = read_mentions(query, publisher_labels=[label])
    state = SearchState()
    (item,) = found
    assert "include" not in allowed_roles(item, state)
    result = apply_roles(state, found, {"1": "exclude"}, "潮位", "new_search")
    assert result.state.publisher.exclude == [label]
    assert result.state.publisher.include == []
    assert result.placed == {"1": "state"}


def test_a_future_quarter_does_not_use_this_year():
    applied = run("明年第一季", ["include"] * 2, state={"topic": "水質"})
    assert applied.state.time is None
    assert "明年" in "".join(applied.notices)


def test_an_impossible_era_day_is_named_without_filtering():
    phrase = "令和元年4月30日"
    applied = run(phrase, ["include"], state={"topic": "水質"})
    assert applied.state.time is None
    assert phrase in "".join(applied.notices)


def test_a_reversed_relative_range_reports_the_correction():
    query = "今年到去年"
    previous = SearchState(topic="水質")
    applied = run(query, ["include"], state=previous.model_dump())
    assert conditions(applied.state) == {"time": "2024/2025"}
    mentions = read_mentions(query, CLOCK)
    notices = turn_notices(query, previous, mentions, applied)
    (notice,) = notices
    assert isinstance(notice, NoticeText)
    assert [item.get("code") for item in notice.items] == ["range_corrected"]


def conditions(state):
    """Shorten the state for the tables below."""
    short = {}
    if state.time:
        short["time"] = f"{state.time.start}/{state.time.end}"
    if state.unapplied_time:
        short["lunar"] = state.unapplied_time.text
    for field in ("formats", "extensions", *CATALOG_FIELDS):
        if group := getattr(state, field):
            joiner = "&" if group.mode == "all" else "|"
            short[field] = joiner.join(group.include) + "".join(
                f"-{value}" for value in group.exclude
            )
    if state.place:
        short["place"] = state.place
    return short


@pytest.mark.parametrize(
    ("query", "time"),
    [
        ("1624 年的古地圖", "1624/1624"),
        ("maps from 1624", "1624/1624"),
        ("1624 到 1662 年的古地圖", "1624/1662"),
        ("maps between 1624 and 1662", "1624/1662"),
        ("1650 年以前的古地圖", "None/1650"),
        ("maps before 1650", "None/1650"),
        ("1870 年以後的古地圖", "1870/None"),
        ("maps since 1870", "1870/None"),
    ],
)
def test_a_period_before_1900_becomes_the_time_condition(query, time):
    topic = "maps" if query.isascii() else "古地圖"
    applied = run(query, ["include"], topic, "new_search")
    assert conditions(applied.state) == {"time": time}
    assert applied.notices == ()


@pytest.mark.parametrize(
    ("period", "roles"),
    [
        ("{}起、到 {}止", ["include", "include"]),
        ("從 {}，到 {}", ["from", "until"]),
        ("自 {}、至 {}", ["from", "until"]),
        ("從 {}開始，到 {}為止", ["include", "include"]),
    ],
)
def test_two_written_days_bound_one_period(period, roles):
    start, end = "2022 年 1 月 1 日", "2023 年 12 月 31 日"
    query = f"找 {period.format(start, end)}的河川水質資料"
    applied = run(query, roles, "河川水質", "new_search")
    assert applied.state.time.model_dump() == {
        "start": "2022-01-01",
        "end": "2023-12-31",
    }


@pytest.mark.parametrize(
    ("query", "roles", "expected"),
    [
        ("2004到2009年", ["include"], {"time": "2004/2009"}),
        ("2016年以後", ["include"], {"time": "2016/None"}),
        ("before 2013", ["include"], {"time": "None/2013"}),
        ("2017年底前", ["until"], {"time": "None/2017"}),
        (
            "2004年以後、2009年以前",
            ["include", "include"],
            {"time": "2004/2009"},
        ),
        ("去年10月", ["include"], {"time": "2024-10/2024-10"}),
        ("2009到2004年", ["include"], {"time": "2004/2009"}),
        # Each year is the end that its role names.
        ("2018、2012 之間", ["until", "from"], {"time": "2012/2018"}),
        ("years 2012, 2018", ["from", "until"], {"time": "2012/2018"}),
        ("2012+", ["from"], {"time": "2012/None"}),
        ("五年內", ["include"], {"time": "2020-06-18/2025-06-18"}),
        ("start 2004, end 2009", ["include"] * 2, {"time": "2004/2009"}),
        ("農曆三月初三", ["include"], {"lunar": "農曆三月初三"}),
        ("KML 或 CSV", ["include", "include"], {"formats": "KML|CSV"}),
        ("同時有 KML 和 CSV", ["include"] * 2, {"formats": "KML&CSV"}),
        ("KML, no PDF", ["include", "exclude"], {"formats": "KML-PDF"}),
        (".gpx 和 .kmz 都要", ["include"] * 2, {"extensions": "gpx&kmz"}),
        ("宜蘭", ["include"], {"place": f"prefer:{YILAN}"}),
        ("只看宜蘭", ["include"], {"place": f"county:{YILAN}"}),
        ("near Yilan", ["near"], {"place": f"near:{YILAN}"}),
        ("南部", ["include"], {"place": "region:南部"}),
        ("英文資料", ["include"], {"language": "eng"}),
        (
            "中文的資料，不要英文資料",
            ["include", "exclude"],
            {"language": "zho-eng"},
        ),
        ("可以商用的", ["include"], {"licence": "open"}),
        ("可以下載的", ["include"], {"file_access": "available"}),
        ("CC BY 或 CC0", ["include"] * 2, {"licence": "cc-by|cc-zero"}),
        (
            "for non-commercial use",
            ["include"],
            {"licence": "open|cc-by-nc-sa"},
        ),
    ],
)
@pytest.mark.parametrize("topic", ["朱鷺", None])
def test_first_search_commits_expressible_roles(query, roles, expected, topic):
    applied = run(query, roles, topic, "new_search")
    if topic is None and query == "宜蘭":
        # A list has no order of relevance in which to prefer a place.
        expected = {"place": f"county:{YILAN}"}
    assert conditions(applied.state) == expected
    assert applied.state.topic == (topic or "")
    assert applied.state.browse == (topic is None)
    assert applied.notices == ()
    assert set(applied.placed.values()) == {"state"}


@pytest.mark.parametrize(
    ("query", "roles", "change"),
    [
        ("改成 2016", ["include"], {"time": "2016/2016"}),
        ("2006年以後", ["include"], {"time": "2006/2009"}),
        ("不限時間", ["remove"], {"time": None}),
        ("取消 2004到2009年 的限制", ["remove"], {"time": None}),
        # An edit of one end keeps the other.
        ("change the end to 2012", ["include"], {"time": "2004/2012"}),
        ("up to 2007 instead", ["include"], {"time": "2004/2007"}),
        ("開始年份改成 2006", ["include"], {"time": "2006/2009"}),
        ("只到 2007", ["until"], {"time": "2004/2007"}),
        ("end it at 2007", ["include"], {"time": "2004/2007"}),
        ("縮到 2007", ["until"], {"time": "2004/2007"}),
        ("2006+", ["from"], {"time": "2006/2009"}),
        ("2006-08", ["include"], {"time": "2006-08/2006-08"}),
        ("2006–15", ["include"], {"time": "2006/2015"}),
        ("也要 CSV", ["also"], {"formats": "KML|CSV-PDF"}),
        ("改成 CSV", ["only"], {"formats": "CSV-PDF"}),
        ("CSV 或 JSON", ["only"] * 2, {"formats": "CSV|JSON-PDF"}),
        ("同時有 CSV 和 JSON", ["only"] * 2, {"formats": "CSV&JSON-PDF"}),
        ("不用 KML 了", ["remove"], {"formats": "-PDF"}),
        ("排除 KML", ["exclude"], {"formats": "-PDF-KML"}),
        ("without KML", ["exclude"], {"formats": "-PDF-KML"}),
        ("不要 KML", ["exclude"], {"formats": "-PDF-KML"}),
        ("PDF can stay too", ["also"], {"formats": "KML|PDF"}),
        ("any format will do", ["remove"], {"formats": None}),
        ("不限格式，但不要 CSV", ["remove", "exclude"], {"formats": "-CSV"}),
        ("改看花蓮", ["include"], {"place": f"prefer:{HUALIEN}"}),
        ("不限地區", ["remove"], {"place": None}),
        # A value after the lifted limit replaces it.
        ("不限時間，2016年", ["remove", "include"], {"time": "2016/2016"}),
        ("any format, just CSV", ["remove", "only"], {"formats": "CSV"}),
        (
            "anywhere in Hualien",
            ["remove", "include"],
            {"place": f"prefer:{HUALIEN}"},
        ),
        ("那附近", ["include"], {"place": f"near:{YILAN}"}),
        ("花蓮附近", ["include"], {"place": f"near:{HUALIEN}"}),
        ("取消宜蘭限制", ["remove"], {"place": None}),
        (
            "取消所有條件",
            ["remove"],
            {"time": None, "formats": None, "place": None},
        ),
        (
            "要 CSV，其他都不限",
            ["only", "remove"],
            {"time": None, "formats": "CSV", "place": None},
        ),
        ("農曆三月初三", ["include"], {"time": None, "lunar": "農曆三月初三"}),
        (
            "不限時間，也要 2016 年",
            ["remove", "include"],
            {"time": "2016/2016"},
        ),
        # An open period that does not meet the one in force replaces it.
        ("2012年以後", ["include"], {"time": "2012/None"}),
        ("從 2012 年開始", ["include"], {"time": "2012/None"}),
        ("until 2002", ["include"], {"time": "None/2002"}),
        ("截至 2007 年底為止", ["include"], {"time": "2004/2007"}),
    ],
)
def test_refinement_changes_only_the_named_field(query, roles, change):
    applied = run(query, roles, state=IBIS)
    before = conditions(SearchState.model_validate(IBIS))
    after = {**before, **change}
    assert conditions(applied.state) == {k: v for k, v in after.items() if v}
    assert applied.state.topic == "朱鷺"
    assert applied.notices == ()


@pytest.mark.parametrize(
    ("query", "roles", "omitted"),
    [
        ("改成 2016", ["unsure"], "2016"),
        ("改成 2016", ["nonsense"], "2016"),
        # The wording says the opposite of the role.
        ("不要 CSV", ["include"], "排除 CSV"),
        ("不要2006年的", ["include"], "排除 2006年"),
        ("2006年以後", ["until"], "2006年"),
        # The wording replaces the whole period, or names both ends.
        ("改成 2006年", ["from"], "2006年"),
        ("2018年以後、2012年以前", ["include"] * 2, "2018年、2012年"),
        # The state has no such form.
        ("2006年", ["exclude"], "排除 2006年"),
        ("2011 和 2016", ["include", "include"], "2011、2016"),
        # The state holds one period, so another one cannot join it.
        ("也要 2016 年", ["include"], "2016 年"),
        ("2016 年的也要", ["include"], "2016 年"),
        ("也看看 2016 年", ["include"], "2016 年"),
        ("add 2016 too", ["include"], "2016"),
        ("也想看 2016 到 2018 年", ["include"], "2016 到 2018 年"),
        # One end cannot move beyond the other.
        ("開始年份改成 2012", ["include"], "2012"),
        ("CSV 更好", ["unsure"], "CSV"),
        # KML stays in force as an alternative, so not all can be required.
        ("同時有 CSV 和 JSON", ["also", "also"], "CSV、JSON"),
        # Each phrase alone would work, but together they contradict.
        ("不要 CSV，也要 CSV", ["exclude", "also"], "排除 CSV、CSV"),
        (
            "取消2004到2009年的限制，要2004到2009年",
            ["remove", "include"],
            "2004到2009年",
        ),
        ("取消 KML 限制，KML", ["remove", "only"], "KML"),
        # "No PDF" cannot lift the exclusion of PDF.
        ("不要 PDF", ["remove"], "排除 PDF"),
        ("SPSS 檔", ["include"], "SPSS"),
        ("近幾年", ["include"], "近幾年"),
        ("2006-15", ["include"], "2006-15"),
        ("最新的日文資料", ["include", "include"], "最新、日文資料"),
        # Cancelling a year that is not in force must not apply it.
        ("取消 2016 年的時間限制", ["include"], "2016 年"),
        ("取消花蓮限制", ["include"], "花蓮"),
        # Nothing in force matches what should go away.
        ("取消 CSV", ["remove"], "CSV"),
        ("2016年，不限時間", ["include", "remove"], "2016年、不限時間"),
        ("just CSV, any format", ["only", "remove"], "CSV、any format"),
        ("北部地區不限", ["include", "remove"], "北部地區、不限"),
        (
            "2011 的 CSV 或 2016 的 PDF",
            ["include"] * 4,
            "2011、CSV、2016、PDF",
        ),
    ],
)
def test_other_roles_keep_the_search_and_name_the_condition(
    query, roles, omitted
):
    applied = run(query, roles, state=IBIS)
    assert applied.state == SearchState.model_validate(IBIS)
    assert applied.notices == (f"未套用的條件：{omitted}。",)
    assert set(applied.placed.values()) == {"notice"}


def test_excluded_places_share_a_notice_that_explains_the_limit():
    roles = ["exclude", "exclude", "include"]
    applied = run("不要花蓮，不要宜蘭，SPSS 檔", roles, state=IBIS)
    ended = {**IBIS, "place": None}
    assert applied.state == SearchState.model_validate(ended)
    omitted, excluded, removed = applied.notices
    assert omitted == "未套用的條件：SPSS。"
    assert excluded.startswith("未套用的條件：排除 花蓮。")
    assert "無法排除地區" in excluded
    assert excluded.items[0]["code"] == "place_exclusion_unapplied"
    assert "宜蘭" not in excluded
    assert "宜蘭" in removed
    assert "花蓮" not in removed


@pytest.mark.parametrize(
    ("query", "roles", "topic", "searched", "notice"),
    [
        ("花蓮或台東", ["include"] * 2, None, "花蓮 台東 朱鷺", "花蓮、台東"),
        ("桃竹苗", ["include"], None, "桃竹苗 朱鷺", "桃竹苗"),
        ("南部附近", ["near"], None, "南部 朱鷺", "南部"),
        ("換成日本的", ["include"], None, "日本 朱鷺", "日本"),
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
    ("query", "roles", "omitted"),
    [
        ("不要宜蘭，要 Yilan", ["unsure", "include"], "排除 宜蘭"),
        ("不是不要宜蘭，要 Yilan", ["unsure", "include"], "宜蘭"),
        # Nobody asked to exclude the surroundings.
        ("宜蘭附近，不要 Yilan", ["unsure", "exclude"], "宜蘭"),
    ],
)
def test_a_name_gets_no_role_against_its_wording(query, roles, omitted):
    applied = run(query, roles, "朱鷺", "new_search")
    assert applied.placed["1"] == "notice"
    assert applied.notices[0].startswith(f"未套用的條件：{omitted}。")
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


def test_one_unused_condition_does_not_hold_back_the_others():
    applied = run(
        "2016年花蓮的朱鷺，不要2018年，CSV",
        ["include", "include", "exclude", "unsure"],
        "朱鷺",
        "new_search",
    )
    assert conditions(applied.state) == {
        "time": "2016/2016",
        "place": f"prefer:{HUALIEN}",
    }
    assert applied.notices == ("未套用的條件：排除 2018年、CSV。",)


@pytest.mark.parametrize(
    ("query", "roles", "topic", "expected"),
    [
        (
            "《2006年植被圖》",
            ["topic"],
            "《2006年植被圖》",
            "《2006年植被圖》",
        ),
        # The planner copied a condition that the state already holds.
        ("2016年以後的朱鷺", ["include"], "2016年以後的朱鷺", "朱鷺"),
        ("CSV 格式的朱鷺", ["include"], "CSV 格式的朱鷺", "朱鷺"),
        ("花蓮附近的朱鷺", ["near"], "花蓮附近的朱鷺", "朱鷺"),
        ("ibis near Hualien", ["near"], "ibis near Hualien", "ibis"),
        ("ibis since 2016", ["include"], "ibis since 2016", "ibis"),
        ("ibis in Hualien", ["include"], "ibis in Hualien", "ibis"),
        ("CSV files, ibis", ["include"], "CSV files ibis", "ibis"),
        (
            "ibis, 2016, CSV only",
            ["include"] * 2,
            "ibis, 2016, CSV only",
            "ibis",
        ),
        ("ibis, CSV files only", ["only"], "ibis, CSV files only", "ibis"),
        ("ibis, Hualien only", ["include"], "ibis, Hualien only", "ibis"),
        ("ibis, 2016 only", ["include"], "ibis, 2016 only", "ibis"),
        # The place is a condition and also begins a longer name.
        ("宜蘭河的朱鷺", ["include"], "宜蘭河的朱鷺", "宜蘭河的朱鷺"),
        ("Hualien River ibis", ["include"], *["Hualien River ibis"] * 2),
    ],
)
def test_topic_keeps_only_its_own_phrases(query, roles, topic, expected):
    applied = run(query, roles, topic, "new_search")
    assert applied.state.topic == expected
    named = [searched_as_text("2006年")] if roles == ["topic"] else []
    assert [*applied.notices] == named


@pytest.mark.parametrize(
    ("query", "words"),
    [
        ("八掌溪淤沙2015到2020年", ["2015到2020年"]),
        ("Bajhang silt 2015-2020", ["2015-2020"]),
        ("1999 集集地震", ["1999"]),
        ("CSV parser", ["CSV"]),
        ("英文資料的 PDF 閱讀器", ["英文資料", "PDF"]),
        ("不限時間", ["不限時間"]),
    ],
)
def test_words_that_only_name_the_subject_are_no_silent_filter(query, words):
    applied = run(query, ["topic"] * len(words), query, "new_search")
    assert applied.state == SearchState(topic=query)
    assert applied.notices == (searched_as_text(*words),)


@pytest.mark.parametrize(
    ("role", "place"),
    [
        ("topic", "topic"),
        ("unsure", "topic"),
        ("include", "notice"),
        ("only", "notice"),
    ],
)
def test_a_format_that_names_the_subject_filters_nothing(role, place):
    topic = "ODS 轉檔工具"
    applied = run(f"{topic}，要 ODS", [role, "include"], topic, "new_search")
    assert conditions(applied.state) == {"formats": "ODS"}
    assert applied.state.topic == topic
    assert applied.placed == {"1": place, "2": "state"}
    # A role that contradicts the topic is not lost silently.
    assert bool(applied.notices) == (place == "notice")


def test_ends_in_the_wrong_order_are_not_swapped():
    applied = run("2018、2012 的朱鷺", ["from", "until"], "朱鷺", "new_search")
    assert conditions(applied.state) == {}
    assert applied.notices == ("未套用的條件：2018、2012。",)


@pytest.mark.parametrize(
    ("query", "roles", "changed", "ended"),
    [
        ("改查水獺，年份照舊", [None], {}, {"formats", "place"}),
        ("改查水獺，同樣地區", [None], {}, {"time", "formats"}),
        ("改查水獺，其他不變", [None], {}, set()),
        # The rest stays when one condition changes.
        (
            "水獺，格式改成 CSV，其他不變",
            ["only", None],
            {"formats": "CSV-PDF"},
            set(),
        ),
        (
            "水獺，格式不變，也要 CSV",
            [None, "also"],
            {"formats": "KML|CSV-PDF"},
            {"time", "place"},
        ),
        (
            "取消所有條件，年份照舊",
            ["remove", "keep"],
            {},
            {"formats", "place"},
        ),
    ],
)
def test_a_new_subject_keeps_the_conditions_that_stay(
    query, roles, changed, ended
):
    applied = run(query, roles, "水獺", "new_search", IBIS)
    assert applied.notices == ()
    before = conditions(SearchState.model_validate(IBIS))
    kept = {name: text for name, text in before.items() if name not in ended}
    assert conditions(applied.state) == {**kept, **changed}


@pytest.mark.parametrize(
    ("query", "roles"),
    [
        ("時間照舊，2015 年的", [None, "include"]),
        ("格式不變，只要 CSV", [None, "only"]),
    ],
)
def test_a_kept_limit_wins_over_an_edit_of_the_same_limit(query, roles):
    applied = run(query, roles, None, "refine", IBIS)
    assert applied.state == SearchState.model_validate(IBIS)
    assert len(applied.notices) == 1


def test_a_new_search_does_not_borrow_the_year_it_ends():
    mentions = read_mentions("白鷺鷥，3月", CLOCK, "2006")
    state = SearchState.model_validate({"topic": "朱鷺", "time": SIX})
    for kind, period in (("refine", "2006-03/2006-03"), ("new_search", None)):
        roles = {"1": "include"}
        applied = apply_roles(state, mentions, roles, "白鷺鷥", kind)
        assert conditions(applied.state).get("time") == period
        assert bool(applied.notices) == (period is None)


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


def test_a_copied_waiver_does_not_turn_a_format_into_a_name():
    query = "朱鷺 CSV 不限時間"
    applied = run(query, ["include", "remove"], query, "new_search")
    assert conditions(applied.state) == {"formats": "CSV"}
    assert applied.state.topic == "朱鷺"
    assert applied.placed == {"1": "state", "2": "state"}


def test_topic_role_keeps_an_unquoted_title_whole():
    title = "2006年植被圖"
    query = f"2006年的資料，圖名是{title}"
    applied = run(query, ["include", "topic"], title, "new_search")
    assert conditions(applied.state) == {"time": "2006/2006"}
    assert applied.state.topic == title


def test_repeated_condition_can_have_two_roles():
    applied = run(
        "我2016年開始賞鳥，找2016年的朱鷺",
        ["unsure", "include"],
        "朱鷺",
        "new_search",
    )
    assert conditions(applied.state) == {"time": "2016/2016"}
    assert applied.placed == {"1": "notice", "2": "state"}


def test_topic_role_without_the_phrase_in_the_topic_is_disclosed():
    applied = run(
        "我 2016 年開始賞鳥，想看朱鷺", ["topic"], "朱鷺", "new_search"
    )
    assert conditions(applied.state) == {}
    assert applied.notices == ("未套用的條件：2016 年。",)


@pytest.mark.parametrize("topic", ["朱鷺", "水獺"])
def test_a_new_search_ends_the_search_in_force(topic):
    applied = run("重新找宜蘭的", ["include"], topic, "new_search", IBIS)
    assert applied.state == SearchState(topic=topic).with_place(
        f"prefer:{YILAN}"
    )


@pytest.mark.parametrize("kind", ["new_search", "refine"])
def test_search_without_subject_or_condition_asks_for_one(kind):
    applied = run("不限時間", ["remove"], None, kind)
    assert applied.state == SearchState()
    assert applied.needs_topic
    assert applied.placed == {"1": "notice"}


def test_new_search_drops_the_conditions_in_force():
    applied = run("CSV 的水獺", ["also"], "水獺", "new_search", IBIS)
    assert applied.state == SearchState.model_validate(
        {"topic": "水獺", "formats": {"include": ["CSV"]}}
    )


def test_nearby_needs_a_town_or_county_in_force():
    for state in ({"topic": "朱鷺"}, {**IBIS, "place": "region:南部"}):
        applied = run("那附近呢", ["near"], state=state)
        assert applied.state == SearchState.model_validate(state)
        assert applied.notices == ("未套用的條件：附近。",)


@pytest.mark.parametrize(
    ("query", "role", "expected"),
    [
        ("也要 CC BY-NC-SA", "also", {"licence": "open|cc-by-nc-sa"}),
        ("改成 CC BY", "only", {"licence": "cc-by"}),
        # The wording says that it replaces, also if the planner adds it.
        ("改成 CC BY", "also", {"licence": "cc-by"}),
        ("授權換成 CC BY 或 CC0", "also", {"licence": "cc-by|cc-zero"}),
        ("change the licence to CC BY", "also", {"licence": "cc-by"}),
        ("add CC BY-NC-SA too", "only", {"licence": "open|cc-by-nc-sa"}),
        ("不能商用的也可以", "remove", {}),
        ("不限授權", "remove", {}),
        ("any license is fine", "remove", {}),
    ],
)
def test_a_follow_up_changes_the_licence(query, role, expected):
    state = {"topic": "朱鷺", "licence": {"include": ["open"]}}
    roles = [role] * len(read_mentions(query, CLOCK))
    applied = run(query, roles, state=state)
    assert conditions(applied.state) == expected
    assert applied.notices == ()


@pytest.mark.parametrize(
    ("query", "roles", "expected"),
    [
        # Here "change to" is about the format, and "as well as" joins two.
        (
            "change the format to PDF with CC BY",
            {"PDF": "only", "CC BY": "also"},
            "cc-zero|cc-by",
        ),
        (
            "CC BY as well as PDF",
            {"CC BY": "only", "PDF": "also"},
            "cc-by",
        ),
        (
            "change it to 2019 and CC BY",
            {"2019": "include", "CC BY": "also"},
            "cc-zero|cc-by",
        ),
        (
            "CC BY as well as Yilan",
            {"CC BY": "only", "Yilan": "include"},
            "cc-by",
        ),
        (
            "PDF, and change the licence to CC BY",
            {"PDF": "also", "CC BY": "also"},
            "cc-by",
        ),
    ],
)
def test_another_condition_keeps_its_own_words(query, roles, expected):
    state = IBIS | {"licence": {"include": ["cc-zero"]}}
    given = [roles[item.text] for item in read_mentions(query, CLOCK)]
    applied = run(query, given, state=state)
    assert conditions(applied.state)["licence"] == expected
    assert applied.notices == ()


@pytest.mark.parametrize(
    ("role", "named"),
    [
        ("include", "CC BY-ND"),
        (
            "exclude",
            "「CC BY-ND」（要依授權篩選，請用結果上方的「授權」按鈕）",
        ),
        ("unsure", "CC BY-ND"),
    ],
)
def test_a_licence_that_the_site_does_not_have_reaches_a_notice(role, named):
    applied = run("CC BY-ND 的朱鷺照片", [role], "朱鷺照片", "new_search")
    assert applied.state == SearchState(topic="朱鷺照片")
    assert applied.notices == (f"未套用的條件：{named}。",)


def test_the_version_of_a_licence_belongs_to_its_phrase():
    query = "CC BY 4.0 的朱鷺照片"
    applied = run(query, ["include"], query, "new_search")
    assert applied.state.topic == "朱鷺照片"
    assert conditions(applied.state) == {"licence": "cc-by"}
    assert applied.notices == ()


def test_clearing_everything_ends_catalog_conditions_too():
    applied = run(
        "clear all filters",
        ["remove"],
        state={**IBIS, "language": {"include": ["eng"]}},
    )
    assert applied.state == SearchState(topic="朱鷺")
    assert applied.placed == {"1": "state"}


def test_mentions_beyond_the_numbered_ones_are_disclosed():
    years = [f"{year}年" for year in range(1990, 2004)]
    mentions = read_mentions("、".join(years), CLOCK)
    roles = {str(n): "topic" for n in range(1, 13)}
    applied = apply_roles(
        SearchState(), mentions, roles, " ".join(years[:12]), "new_search"
    )
    assert applied.notices == (
        searched_as_text(*years[:12]),
        "未套用的條件：2002年、2003年。",
    )


TIMES = (
    ("1999年", ("1999", "1999")),
    ("2004到2009年", ("2004", "2009")),
    ("2009年", ("2009", "2009")),
    ("民國98年", ("2009", "2009")),
    ("2012-05", ("2012-05", "2012-05")),
    ("去年", ("2024", "2024")),
    ("近幾年", ()),
)
FILES = (
    ("SPSS", ()),
    ("KML", ("KML",)),
    ("KML 檔", ("KML",)),
    ("CSV", ("CSV",)),
    ("PDF", ("PDF",)),
)
SUFFIXES = ((".gpx", ("gpx",)), (".kmz", ("kmz",)), (".tar.gz", ("tar.gz",)))
PLACES = (
    ("宜蘭", (f"county:{YILAN}",)),
    ("Yilan", (f"county:{YILAN}",)),
    ("Hualien", (f"county:{HUALIEN}",)),
    ("嘉義", (f"county:{CHIAYI_COUNTY}", f"county:{CHIAYI_CITY}")),
    ("南部", ("region:南部",)),
    ("韓國", ()),
)
CUES = {
    "time": (
        *("", "from", "until", "unclear_bound", "whole", "exclude", "remove"),
    ),
    "formats": ("", "exclude", "remove", "together"),
    "extensions": ("", "exclude", "remove", "together"),
    "place": ("", "exclude", "only"),
    "language": ("",),
    "licence": ("",),
    "file_access": ("",),
}
OTHERS = {
    "time": (
        Mention("time", "不限時間", cue="any"),
        Mention("time", "年份照舊", cue="keep"),
        Mention("time", "農曆三月初三", cue="lunar"),
        Mention("time", "2006年", ("2006", "2006"), "topic"),
    ),
    "formats": (
        Mention("formats", "any format", cue="any"),
        Mention("formats", "格式不變", cue="keep"),
    ),
    "extensions": (Mention("extensions", "不限副檔名", cue="any"),),
    "place": (
        Mention("place", "不限地區", cue="any"),
        Mention("place", "同樣地區", cue="keep"),
        Mention("place", "附近", cue="nearby"),
    ),
    "all": (
        Mention("all", "取消所有條件", cue="any"),
        Mention("all", "其他不變", cue="keep"),
    ),
    "language": (
        Mention("language", "日文資料"),
        Mention("language", "不限語言", cue="any"),
    ),
    "licence": (
        Mention("licence", "CC BY-NC"),
        Mention("licence", "any license", cue="any"),
        Mention("licence", "授權不變", cue="keep"),
    ),
    "file_access": (Mention("file_access", "不限取得方式", cue="any"),),
    "publisher": (Mention("publisher", "不限發布者", cue="any"),),
    "data_type": (
        Mention("data_type", "any data type", cue="any"),
        Mention("data_type", "資料類型不變", cue="keep"),
    ),
    "other": (
        Mention("other", "最新", cue="latest"),
        Mention("other", "環保署發布"),
    ),
}
VALUES = {
    "time": TIMES,
    "formats": FILES,
    "extensions": SUFFIXES,
    "place": PLACES,
    "language": (("英文資料", ("eng",)), ("中文的資料", ("zho",))),
    "licence": (
        ("可以商用", ("open",)),
        ("CC BY", ("cc-by",)),
        ("非商業使用", ("open", "cc-by-nc-sa")),
    ),
    "file_access": (("可以下載", ("available",)),),
}


def field_mentions(field):
    if field not in VALUES:
        return st.sampled_from(OTHERS[field])
    valued = st.builds(
        lambda pair, cue: Mention(
            field, *pair, cue if pair[1] or cue != "together" else ""
        ),
        st.sampled_from(VALUES[field]),
        st.sampled_from(CUES[field]),
    )
    return st.one_of(valued, valued, st.sampled_from(OTHERS[field]))


# Few fields in one turn, so that their edits often meet.
MENTIONS = (
    st.lists(st.sampled_from(sorted(OTHERS)), min_size=1, unique=True)
    .flatmap(
        lambda fields: st.lists(
            st.one_of(*map(field_mentions, fields)),
            min_size=1,
            max_size=5,
            unique_by=lambda mention: mention.text,
        )
    )
    .map(tuple)
)


def groups(values):
    return st.none() | st.builds(
        lambda members, split, mode: {
            "mode": mode,
            "include": members[:split],
            "exclude": members[split:],
        },
        st.lists(st.sampled_from(values), min_size=1, max_size=3, unique=True),
        st.integers(min_value=0, max_value=3),
        st.sampled_from(("any", "all")),
    )


STATES = st.builds(
    # Without a topic, the program turns a preferred area into a filter.
    lambda topic, time, lunar, formats, extensions, place, chosen: (
        SearchState.model_validate(
            {
                "topic": topic or "",
                "browse": topic is None,
                "time": time,
                "unapplied_time": lunar if time is None else None,
                "formats": formats,
                "extensions": extensions,
                "place": place
                if topic
                else place and place.replace("prefer:", "county:"),
                **chosen,
            }
        )
    ),
    st.sampled_from(("朱鷺", "ibis 1999年", None)),
    st.sampled_from(
        (
            None,
            {"start": "2004", "end": "2009"},
            {"start": "2009", "end": None},
            {"start": None, "end": "1999"},
        )
    ),
    st.sampled_from((None, {"calendar": "lunar", "text": "農曆正月"})),
    groups(("KML", "CSV", "PDF", "JSON")),
    groups(("gpx", "kmz", "zip")),
    st.sampled_from(
        (None, f"prefer:{YILAN}", f"county:{HUALIEN}", "region:南部")
    ),
    st.sampled_from(
        (
            {},
            {"publisher": {"include": ["北岸台"]}},
            {
                "data_type": {"exclude": ["image"]},
                "language": {"include": ["eng"]},
            },
            {"licence": {"include": ["open"], "exclude": ["cc-by-sa"]}},
        )
    ),
) | st.just(SearchState())
ANY_ROLE = st.sampled_from(
    sorted({r for role in ROLES.values() for r in role})
)


EXAMPLES = settings(max_examples=400)


@st.composite
def turns(draw):
    mentions, state = draw(MENTIONS), draw(STATES)
    if draw(st.booleans()):
        # Otherwise all of them stand in one list.
        mentions = tuple(
            replace(item, run=number) for number, item in enumerate(mentions)
        )
    roles = {}
    for number, mention in enumerate(mentions, 1):
        roles_offered = allowed_roles(mention, state)
        offered = st.sampled_from(roles_offered)
        # The plain role is include, or remove for a waiver.
        plain = st.just(
            "include" if "include" in roles_offered else roles_offered[-1]
        )
        # Mostly answers the schema permits, and sometimes any other.
        role = draw(
            st.one_of(offered, plain, plain, offered, ANY_ROLE, st.none())
        )
        if role is not None:
            roles[str(number)] = role
    words = ["朱鷺", "ibis", "的", "和", *(m.text for m in mentions)]
    topic = draw(
        st.none()
        | st.lists(st.sampled_from(words), max_size=5).map(" ".join)
        | st.lists(st.sampled_from(words), max_size=5).map("的".join)
    )
    searches = st.sampled_from(sorted(SEARCH_KINDS))
    kind = draw(st.one_of(searches, searches, st.sampled_from(KINDS)))
    return state, mentions, roles, topic, kind


def ends_match(state, mention, sides):
    ends = state.time.start, state.time.end
    return all(
        ends[side] is not None
        and date_bounds(ends[side])[side]
        == date_bounds(mention.values[side])[side]
        for side in sides
    )


def limit_lifted(state, mention, others):
    """Only what the other placed mentions set or keep may remain."""
    everything = {"time", "formats", "extensions", "place", *CATALOG_FIELDS}
    fields = everything if mention.field == "all" else {mention.field}
    fields = fields - {other.field for other in others}
    left = [getattr(state, field) for field in fields]
    if "time" in fields:
        left.append(state.unapplied_time)
    return not any(left)


def check_lift(applied, slots, roles, number):
    """A lifted limit is gone, and no earlier value contradicts it."""
    edits = {
        n: m
        for n, m in slots.items()
        if applied.placed[n] == "state" and m.cue != "any"
    }
    lifted = slots[number]
    assert limit_lifted(applied.state, lifted, edits.values())
    assert not any(
        mention.field == lifted.field
        and role_of(n, slots, roles) not in {"remove", "exclude"}
        and int(n) < int(number)
        for n, mention in edits.items()
    )


# A place that no filter holds also ends the area in force.
EDITS = {"state", "text", "ended"}


def check_kept(applied, slots, number, before):
    """A kept limit stays as it was, unless another mention edits it."""
    edited = {
        mention.field
        for n, mention in slots.items()
        if applied.placed[n] in EDITS and mention.cue != "keep"
    }
    field = slots[number].field
    fields = {"time", "formats", "extensions", "place", *CATALOG_FIELDS}
    for name in (fields if field == "all" else {field}) - edited:
        assert held(applied.state, name) == held(before, name)


def held(state, name):
    """Read a condition; a list may only name the area it preferred."""
    value = getattr(state, name)
    if name == "place" and value:
        return value.replace("prefer:", "county:")
    return value


def separate_ends(slots, roles, placed):
    """Whether two dates without a cue are the ends, in either order."""
    ends = [
        roles.get(number)
        for number, mention in slots.items()
        if placed[number] == "state"
        and mention.field == "time"
        and roles.get(number) in {"from", "until"}
    ]
    return sorted(ends) == ["from", "until"]


def role_of(number, slots, roles):
    """Without a role, a name has the one role of its area's other names."""
    mention, role = slots[number], roles.get(number, "unsure")
    if role != "unsure" or mention.field != "place" or len(mention.values) > 1:
        return role
    others = {
        roles.get(other, "unsure")
        for other, item in slots.items()
        if item.values and item.values == mention.values
    } - {"unsure"}
    return others.pop() if len(others) == 1 else role


def check_committed(applied, slots, roles, number, before):
    """The state holds what this mention and its role ask for."""
    # The wording alone keeps a limit, without a role.
    mention, role = slots[number], role_of(number, slots, roles)
    if mention.cue == "any":
        check_lift(applied, slots, roles, number)
        return
    if mention.cue == "keep":
        check_kept(applied, slots, number, before)
        return
    if mention.cue == "nearby":
        kind, _, area = applied.state.place.partition(":")
        assert kind == "near" and area == before.place.partition(":")[2]
        return
    if separate_ends(slots, roles, applied.placed):
        role = {"from": "end", "until": "end"}.get(role, role)
    assert fulfilled(applied.state, mention, role)


def fulfilled(state, mention, role):
    """Read the committed state without the code under test."""
    condition = getattr(state, mention.field)
    if mention.cue == "lunar":
        return condition is None and state.unapplied_time.text == mention.text
    check = {"time": time_fulfilled, "place": place_fulfilled}
    return check.get(mention.field, file_fulfilled)(state, mention, role)


def time_fulfilled(state, mention, role):
    if role in {"remove", "exclude"}:
        return state.time is None or not ends_match(state, mention, (0, 1))
    if role == "end":
        return any(ends_match(state, mention, (side,)) for side in (0, 1))
    side = {"from": (0,), "until": (1,)}
    if sides := side.get(role) or side.get(mention.cue):
        return ends_match(state, mention, sides)
    first, last = mention.values
    return (state.time.start is None or state.time.start <= first) and (
        state.time.end is None or last <= state.time.end
    )


def place_fulfilled(state, mention, role):
    area = (state.place or "").partition(":")[2]
    keys = [key.partition(":")[2] for key in mention.values]
    ends = role in {"remove", "exclude"}
    return area not in keys if ends else [area] == keys


def file_fulfilled(state, mention, role):
    group = getattr(state, mention.field)
    include = set(group.include) if group else set()
    exclude = set(group.exclude) if group else set()
    values = set(mention.values)
    if role == "remove":
        return not values & (include | exclude)
    if role == "exclude":
        return values <= exclude
    # One value alone is stored as "any".
    joined = mention.cue != "together" or len(include) == 1
    return values <= include and (joined or group.mode == "all")


def omitted_labels(notices):
    return [
        label["value"]
        for notice in notices
        for item in notice.items
        if item["code"] == "conditions_omitted"
        for label in item["params"]["labels"]
    ]


def runs_on(mention, topic):
    """Whether the phrase begins a longer name in the planner's topic."""
    gap = " ?" if mention.text.isascii() else ""
    name = re.escape(mention.text) + gap + r"(?!的)\w"
    return mention.field != "time" and bool(re.search(name, topic))


def check_place(place, mention, state):
    if place == "order":
        assert mention.cue == "latest"
        assert not (state.time or state.unapplied_time)
    if place in {"topic", "text"}:
        assert mention.text in state.topic
    if place == "text":
        assert state.place is None
    if place == "ended":
        assert getattr(state, mention.field) is None or (
            mention.field == "place" and state.place.startswith("prefer:")
        )


@example(
    (
        SearchState(),
        (Mention("time", "2015到2020年", ("2015", "2020")),),
        {"1": "topic"},
        "八掌溪淤沙2015到2020年",
        "new_search",
    )
)
@EXAMPLES
@given(turns())
def test_every_mention_has_exactly_one_place(turn):
    """Check the same generated turn from the reply and state sides."""
    state, mentions, roles, topic, kind = turn
    applied = apply_roles(state, mentions, roles, topic, kind)
    check_placements(turn, applied)
    check_visible(state, mentions, applied)
    check_state_from_placements(turn, applied)
    check_only_requested_values(turn, applied.state)
    check_wording(turn, applied)
    check_new_topic(turn, applied)


def check_placements(turn, applied):
    state, mentions, roles, topic, _ = turn
    slots = numbered(mentions)
    assert applied.placed.keys() == slots.keys()
    left_out = [
        mention
        for number, mention in slots.items()
        if applied.placed[number] in {"notice", "text", "ended"}
    ]
    named = "".join(applied.notices).casefold()
    assert all(mention.text.casefold() in named for mention in left_out)
    if left_out:
        assert applied.notices
    for number, mention in slots.items():
        role = roles.get(number)
        if applied.placed[number] == "state":
            check_committed(applied, slots, roles, number, state)
        elif applied.placed[number] == "topic":
            assert role == "topic" or runs_on(mention, topic)
        check_place(applied.placed[number], mention, applied.state)


@settings(max_examples=100)
@given(STATES, st.sampled_from(CUES["place"]), st.data())
def test_a_second_name_of_an_area_changes_nothing(state, cue, data):
    name = Mention("place", "宜蘭", (f"county:{YILAN}",), cue)
    role = data.draw(st.sampled_from(allowed_roles(name, state)))
    kind = data.draw(st.sampled_from(sorted(SEARCH_KINDS)))
    alone = apply_roles(state, (name,), {"1": role}, "朱鷺", kind)

    names = name, Mention("place", "Yilan", name.values)
    roles = role, data.draw(st.sampled_from((role, "unsure")))
    if data.draw(st.booleans()):
        names, roles = names[::-1], roles[::-1]
    numbers = dict(zip("12", roles, strict=True))
    both = apply_roles(state, names, numbers, "朱鷺", kind)
    assert both.state == alone.state
    assert {*both.placed.values()} == {*alone.placed.values()}


def shown_as_filter(state, mention):
    """Whether the condition row has the value of the mention.

    "Since 2009" names 2009, although it has no end.
    """
    condition = getattr(state, mention.field, None)
    if condition is None:
        return False
    if mention.field == "time":
        ends = enumerate((condition.start, condition.end))
        return ends_match(state, mention, [side for side, end in ends if end])
    return bool({*mention.values} & {*condition.include, *condition.exclude})


def check_visible(state, mentions, applied):
    """A condition shows each mention, or the reply names it.

    Only a lift and a "keep" may do nothing without a word: 不限時間 and
    年份照舊 when no period is in force.
    """
    texts = "".join(applied.notices).casefold()
    assert all(mention.text.casefold() in texts for mention in applied.named)
    # The trace counts these.
    named = {(mention.field, mention.text) for mention in applied.named}
    fields = {
        field
        for search in (state, applied.state)
        for field, *_ in changes.conditions(search)
    }
    for mention, place in zip(mentions, applied.placed.values(), strict=True):
        if (mention.field, mention.text) in named:
            continue
        if place == "topic":
            assert shown_as_filter(applied.state, mention)
        elif mention.cue in {"any", "keep"}:
            assert place == "state"
        elif place != "order":
            # The search has the condition, or lost it in this turn.
            assert place == "state"
            assert fields & {mention.field, "unapplied_time"}


def test_a_name_that_is_also_a_filter_needs_no_notice():
    pdf = Mention("formats", "PDF", ("PDF",))
    roles = {"1": "topic", "2": "only"}
    applied = apply_roles(
        SearchState(), (pdf, pdf), roles, "PDF readers", "new_search"
    )
    assert applied.placed == {"1": "topic", "2": "state"}
    assert (applied.notices, applied.named) == ((), ())


@st.composite
def messages(draw):
    """Write a message and answer it as the schema permits."""
    written = [text for values in VALUES.values() for text, _ in values]
    written += [mention.text for field in OTHERS.values() for mention in field]
    words = st.sampled_from([*written, *("朱鷺", "ibis", "水獺") * 4])
    parts = draw(st.lists(words, min_size=1, max_size=5))
    query = draw(st.sampled_from(("", " ", "，", "的", "和"))).join(parts)
    state = draw(STATES)
    mentions = read_mentions(query, CLOCK, committed_year(state.time))
    roles = {
        key: draw(st.sampled_from(allowed_roles(mention, state)))
        for key, mention in numbered(mentions[:MAX_MENTIONS]).items()
        if not keeps(state, mention)
    }
    kinds = SEARCH_KINDS if state.has_search else ("new_search",)
    return query, state, mentions, roles, draw(st.sampled_from(kinds))


@EXAMPLES
@given(messages(), st.booleans())
def test_a_topic_from_the_message_hides_no_mention(message, own_topic):
    """The topic is the message, or what the code leaves of it."""
    query, state, mentions, roles, kind = message
    reply = {"kind": kind, "roles": roles, "topic": query}
    read = read_reply(
        json.dumps(reply),
        query,
        state,
        mentions,
        {},
        Reading(own_topic=own_topic),
    )
    applied = apply_roles(state, mentions, read.roles, read.topic, read.kind)
    check_visible(state, mentions, applied)


def check_state_from_placements(turn, applied):
    state, mentions, roles, topic, kind = turn
    kept = {n: r for n, r in roles.items() if applied.placed[n] != "notice"}
    # Without its role, a name would take the one of the area's other name.
    slots = numbered(mentions)
    kept |= {n: roles[n] for n in roles if role_of(n, slots, kept) != "unsure"}
    fields = {"time", "formats", "extensions", "place", *CATALOG_FIELDS}
    assert (
        apply_roles(state, mentions, kept, topic, kind).state == applied.state
    )
    if kind not in SEARCH_KINDS:
        assert applied.state == state
        assert set(applied.placed.values()) <= {"notice"}
    edited = {
        mention.field: mention.cue
        for mention, place in zip(mentions, applied.placed.values())
        if place in EDITS
    }
    ended = kind == "new_search" or "all" in edited
    base = SearchState() if ended else state
    if edited.get("all") == "keep":
        base = state
    if applied.state != state:
        for field in fields - {*edited}:
            assert held(applied.state, field) == held(base, field)


def check_only_requested_values(turn, after):
    state, mentions, roles, _, _ = turn
    asked = {"include": set(), "exclude": set()}
    for number, mention in enumerate(mentions, 1):
        role = roles.get(str(number))
        side = "include" if role in {"also", "only"} else role
        if side in asked:
            asked[side].update(mention.values)
    for field in ("formats", "extensions"):
        for side, values in asked.items():
            before = set(getattr(getattr(state, field), side, ()))
            now = set(getattr(getattr(after, field), side, ()))
            assert now <= before | values


def check_wording(turn, applied):
    _, mentions, roles, _, _ = turn
    permitted = {
        "exclude": {"exclude", "remove"},
        "remove": {"remove"},
        "any": {"remove"},
        "nearby": {"include", "near"},
        "from": {"include", "remove"},
        "until": {"include", "remove"},
        "whole": {"include", "remove"},
    }
    for number, mention in enumerate(mentions, 1):
        key = str(number)
        if applied.placed[key] == "state" and mention.cue in permitted:
            role = role_of(key, numbered(mentions), roles)
            assert role in permitted[mention.cue]


def check_new_topic(turn, applied):
    state, mentions, roles, topic, _ = turn
    if applied.state.topic in {"", state.topic}:
        return
    kept = [
        mention.text
        for role, mention in numbered(mentions).items()
        if roles.get(role) == "topic"
    ]
    for number, mention in enumerate(mentions, 1):
        if (
            applied.placed[str(number)] not in {"topic", "text"}
            and not any(mention.text in text for text in kept)
            and not runs_on(mention, topic or "")
        ):
            assert mention.text not in applied.state.topic


def test_state_survives_the_public_wire():
    applied = run("2016年花蓮的朱鷺", ["include"] * 2, "朱鷺", "new_search")
    wire = json.loads(applied.state.model_dump_json())
    assert SearchState.model_validate(wire) == applied.state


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


@pytest.mark.parametrize(
    ("query", "phrase"),
    [
        ("不要 2020 年以前的", "排除 2020 年以前"),
        ("2020 年以後的不要", "排除 2020 年以後"),
        ("exclude data before 2020", "排除 before 2020"),
        ("skip 2020 and later", "排除 2020 and later"),
        ("不要 2020 年的", "排除 2020 年。"),
    ],
)
def test_a_notice_names_the_whole_excluded_period(query, phrase):
    mentions = read_mentions(query, CLOCK, None)
    state = SearchState(topic="dune")
    result = apply_roles(state, mentions, {"1": "exclude"}, None, "refine")
    assert result.state == state
    assert phrase in "".join(result.notices)


@pytest.mark.parametrize("query", ["周邊商品", "想看周邊商品", "nearly done"])
def test_a_word_for_near_without_a_place_is_no_condition(query):
    assert read_mentions(query, CLOCK, None) == ()


def near(query, kind, topic):
    state = SearchState(topic="dune", place=f"prefer:{YILAN}")
    mentions = read_mentions(query, CLOCK, None)
    return apply_roles(state, mentions, {"1": "include"}, topic, kind)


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


@pytest.mark.parametrize(
    ("query", "count", "period"),
    [
        ("2024 年 8 月 1 日前一週", 1, "2004/2009"),
        ("8 月 1 日前一週和上一年度第一季", 3, "2024-01/2024-03"),
        ("找 2024 年 8 月 1 日前一週", 1, None),
        ("找 2024 年 8 月 1 日前一週和上一年度第一季", 2, "2024-01/2024-03"),
        ("找 2024 年 8 月 1 日前一週和上週", 2, "2025-06-09/2025-06-15"),
        ("找前一週和 2024-08-01 前一週", 2, "2025-06-09/2025-06-15"),
        ("找 2024-08-01 前一週和民國 113 年 9 月 1 日前一週", 2, None),
        ("找 2022 年到 2023 年和 2025 年", 2, None),
        (
            "找 2022 年 1 月 1 日起，至 2023 年 12 月 31 日止，以及 2025 年",
            3,
            None,
        ),
    ],
)
def test_only_usable_periods_reach_the_search(query, count, period):
    topic = "河川水質" if query.startswith("找") else None
    kind = "new_search" if topic else "refine"
    if topic:
        query += "的河川水質資料"
    applied = run(query, ["include"] * count, topic, kind, IBIS)
    assert conditions(applied.state).get("time") == period
    assert applied.notices


@pytest.mark.parametrize(
    ("query", "roles", "years"),
    [
        ("再加上 2010 年", ["include"], "2004/2010"),
        ("再加上 2001 到 2003 年", ["include"], "2001/2009"),
        ("also add 2008 to 2012", ["include"], "2004/2012"),
        ("再加上 2010 年 3 月", ["include"], None),
        ("也加上 2011 年", ["include"], None),
        ("add 2001 as well", ["include"], None),
        (
            "2019 年的 CSV 或 2020 年的 csv",
            ["include", "only"] * 2,
            "2019/2020",
        ),
        ("2020、2021 年", ["include"] * 2, "2020/2021"),
        ("找 2022 年、2023 年的河川水質資料", ["include"] * 2, "2022/2023"),
        ("上一年度與 2024 年第一季", ["include"] * 2, None),
        ("2018、2019 和 2020 年", ["include"] * 3, "2018/2020"),
        ("2020 or 2019", ["include"] * 2, "2019/2020"),
        ("2020 年 12 月或 2021 年", ["include"] * 2, "2020-12/2021"),
        ("2018 或 2020 年", ["include"] * 2, None),
        ("2018 and 2021", ["include"] * 2, None),
        # The second period narrows the first one.
        ("近十年，限定 2016 到 2020 年", ["include"] * 2, None),
        ("the last 10 years, limited to 2016-2020", ["include"] * 2, None),
    ],
)
def test_periods_join_when_no_other_date_lies_between(query, roles, years):
    applied = run(query, roles, state=IBIS)
    start, end = (years or "2004/2009").split("/")
    assert applied.state.time.start == start
    assert applied.state.time.end == end
    assert bool(applied.notices) == (years is None)


@pytest.mark.parametrize(
    ("query", "roles", "formats", "left"),
    [
        ("也要 CSV。改一下，只要 XLSX", ["also", "only"], "XLSX-PDF", "CSV"),
        ("加上 JSON，算了，只要 CSV", ["also", "only"], "CSV-PDF", "JSON"),
        ("add CSV. No, only JSON", ["also", "only"], "JSON-PDF", "CSV"),
        ("只要 CSV。JSON 也可以", ["only", "also"], "CSV|JSON-PDF", None),
        # One list has one restriction.
        ("改成 CSV 和 XLSX", ["also", "only"], "CSV|XLSX-PDF", None),
        (
            "JSON, CSV or XLSX",
            ["also", "also", "only"],
            ("JSON|CSV|XLSX-PDF"),
            None,
        ),
    ],
)
def test_the_last_restriction_replaces_the_earlier_formats(
    query, roles, formats, left
):
    applied = run(query, roles, state=IBIS)
    assert conditions(applied.state)["formats"] == formats
    assert omitted_labels(applied.notices) == ([left] if left else [])


@pytest.mark.parametrize(
    ("query", "roles", "formats"),
    [
        ("改成 CSV", ["also"], "CSV-PDF"),
        ("改成 CSV檔", ["only"], "CSV-PDF"),
        ("改用 CSV", ["also"], "CSV-PDF"),
        ("格式換成 CSV 和 JSON", ["also", "also"], "CSV|JSON-PDF"),
        ("switch to CSV", ["also"], "CSV-PDF"),
        ("change the format to CSV", ["also"], "CSV-PDF"),
        # These replace the format that they name, and no other one.
        ("把 KML 換成 CSV", ["remove", "also"], "CSV-PDF"),
        ("把 SHP 換成 CSV", ["unsure", "also"], "KML|CSV-PDF"),
        ("也要 CSV", ["also"], "KML|CSV-PDF"),
        ("add CSV", ["also"], "KML|CSV-PDF"),
    ],
)
def test_a_replacement_does_not_add_a_format(query, roles, formats):
    applied = run(query, roles, state=IBIS)
    assert conditions(applied.state)["formats"] == formats


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("排除宜蘭", "place"),
        ("not Yilan", "place"),
        ("不要 2004 到 2009 年", "time"),
        ("exclude 2004-2009", "time"),
    ],
)
def test_an_excluded_limit_ends_and_the_person_is_told(query, field):
    applied = run(query, ["exclude"], state=IBIS)
    assert getattr(applied.state, field) is None
    assert applied.placed == {"1": "ended"}
    assert applied.notices


def test_a_repeated_condition_is_looked_up_once_for_each_copy(monkeypatch):
    lookups = []
    copied = topic_text.copied_in

    def counted(*args, **options):
        lookups.append(args)
        return copied(*args, **options)

    monkeypatch.setattr(topic_text, "copied_in", counted)
    mentions = read_mentions("今天" * 60 + "的水位", CLOCK)
    roles = dict.fromkeys(numbered(mentions), "include")
    topic = "今天" * 20 + "水位"
    applied = apply_roles(SearchState(), mentions, roles, topic, "new_search")
    assert applied.state.topic == "水位"
    # At the end, each of the two readings finds no more copies.
    assert len({(item.cue, item.text) for item in mentions}) == 2
    assert len(lookups) == 22


def test_a_condition_in_the_message_is_found_at_its_own_place(monkeypatch):
    checked = []
    around = topic_text._around

    def counted(topic, match, field):
        checked.append(match)
        return around(topic, match, field)

    monkeypatch.setattr(topic_text, "_around", counted)
    message = "水位" + ".csv要" * 40
    mentions = read_mentions(message)
    roles = dict.fromkeys(numbered(mentions), "include")
    apply_roles(SearchState(), mentions, roles, message, "new_search")
    # Checking every copy for every condition would need 40 times as many.
    assert len(checked) <= 4 * len(mentions)


def test_only_the_last_copy_of_a_place_is_read_before_it_leaves(monkeypatch):
    read = []
    without_distance = topic_text.cues.without_distance

    def counted(text):
        read.append(text)
        return without_distance(text)

    monkeypatch.setattr(topic_text.cues, "without_distance", counted)
    copies = 40
    message = "臺南" * copies + " 水質"
    mentions = read_mentions(message)
    roles = dict.fromkeys(numbered(mentions), "include")
    # The planner's topic isn't the message, so its places have no offsets.
    applied = apply_roles(
        SearchState(), mentions, roles, message + "資料", "new_search"
    )
    assert applied.state.topic == "水質資料"
    # Each copy needs only the words before it and behind it.
    assert len(read) == 2 * copies


def test_a_repeated_file_name_is_looked_up_once_in_the_topic(monkeypatch):
    lookups = []
    copied = apply.copied_in

    def counted(*args, **options):
        lookups.append(options)
        return copied(*args, **options)

    monkeypatch.setattr(apply, "copied_in", counted)
    mentions = read_mentions("PDF readers、" * 30)
    roles = dict.fromkeys(numbered(mentions), "topic")
    topic = "PDF readers"
    applied = apply_roles(SearchState(), mentions, roles, topic, "new_search")
    assert applied.state.topic == topic
    assert lookups.count({"inside": True}) == 1 < len(mentions)


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("和牛的產量", "和牛的產量"),
        ("及格率", "及格率"),
        ("與會人數，CSV", "與會人數"),
        ("2019 年的和平島公園", "和平島公園"),
        ("臺南市的及時雨量", "及時雨量"),
        ("CSV，與鯨共游紀錄", "與鯨共游紀錄"),
        ("埃及", "埃及"),
        ("2019 年公民參與", "公民參與"),
        ("總和，PDF", "總和"),
        ("海龜，2019 年和 2021 年", "海龜"),
        ("2019 年、2020 年及 2021 年的海龜", "海龜"),
    ],
)
def test_a_connecting_character_can_belong_to_a_word(query, topic):
    mentions = read_mentions(query)
    roles = dict.fromkeys(numbered(mentions), "include")
    result = apply_roles(SearchState(), mentions, roles, query, "new_search")
    assert result.state.topic == topic


@pytest.mark.parametrize(
    ("topic", "left"),
    [
        ("大安區的及格率", "及格率"),
        ("和平島公園 大安區", "和平島公園"),
        ("大安區和服展", "和服展"),
        ("大安區 和 海龜", "海龜"),
        ("埃及文物，埃及 大安區", "埃及文物，埃及"),
    ],
)
def test_a_word_stays_whole_beside_a_chosen_place(topic, left):
    """The text can't tell 和海龜 from 和服, so only a lone 和 goes."""
    assert topic_text.without_place_name(topic, "大安區") == left


def test_a_place_repeated_behind_a_distance_leaves_the_topic():
    """The first copy takes the distance with it, so the next one moves."""
    topic = "here within 5 km of Hsinchu Hsinchu"
    assert topic_text.without_place_name(topic, "Hsinchu") == "here"
