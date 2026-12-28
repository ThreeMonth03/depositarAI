"""Read each written condition once, with the value the state would hold."""

from dataclasses import replace
from itertools import permutations

import pytest

from depositarai.api.conversation.dates import time
from depositarai.api.conversation.dates.calendar_eras import fiscal_year_offset
from depositarai.api.conversation.dates.calendar_masking import (
    with_breaks,
    without_quantities,
)
from depositarai.api.conversation.dates.civil_dates import stated_years
from depositarai.api.conversation.places.matching import _near_place
from depositarai.api.conversation.turn import time_cues
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.file_polarity import (
    file_polarity,
    nearby_refusal,
)
from depositarai.api.conversation.turn.mention_parts import Found, unread
from depositarai.api.conversation.turn.mentions import (
    MAX_MENTIONS,
    own_words,
    read_mentions,
)
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.turn.wording import (
    lifted_fields,
    periods,
    subject_refusals,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.publishers import names_from_labels
from depositarai.catalog.query import MAX_QUERY_CHARS
from tests.support.growth import cost_ratio

TAIPEI = "63000"
NEW_TAIPEI = "65000"
YILAN = "10002"
HUALIEN = "10015"
TAITUNG = "10014"
CHIAYI_COUNTY = "10010"
CHIAYI_CITY = "10020"

CLOCK = {
    "reference_time": "2025-06-18T09:00:00+08:00",
    "timezone": "Asia/Taipei",
}


def read(query, context=CLOCK):
    return [
        (mention.field, mention.text, mention.values, mention.cue)
        for mention in read_mentions(query, context)
    ]


@pytest.mark.parametrize(
    ("query", "phrase", "label"),
    [
        ("找台北市政府發布的空氣品質", "台北市政府發布", "臺北市政府"),
        ("由中央研究院提供的土壤", "由中央研究院提供", "中央研究院"),
        ("臺南市政府發布的潮位", "臺南市政府發布", "臺南市政府"),
        ("環保署發布的空污", "環保署發布", "環保署"),
        ("環境部發布的空污", "環境部發布", "環境部"),
        (
            "published by BAY LAB EAST",
            "published by BAY LAB EAST",
            "Bay Lab East",
        ),
        (
            "issued by Bay Lab (A+B)",
            "issued by Bay Lab (A+B)",
            "Bay Lab (A+B)",
        ),
        ("released by STRAßE LAB", "released by STRAßE LAB", "Straße Lab"),
        ("provided by İzmir Lab", "provided by İzmir Lab", "İzmir Lab"),
        ("北岸中心發布的潮位", "北岸中心發布", "北岸中心股份有限公司"),
        (
            "北岸中心有限公司出版的潮位",
            "北岸中心有限公司出版",
            "北岸中心有限公司",
        ),
        (
            "published by 北岸中心股份有限公司",
            "published by 北岸中心股份有限公司",
            "北岸中心股份有限公司",
        ),
    ],
)
def test_publisher_phrase_keeps_its_words_and_longest_label(
    query, phrase, label
):
    labels = [label, "臺南", "Bay Lab", "環保署", "環境部", label]
    if "有限公司" in phrase:
        labels += ["北岸中心有限公司", "北岸中心股份有限公司"]
    (item,) = read_mentions(query, publisher_labels=labels)
    assert (item.field, item.text, item.values) == (
        "publisher",
        phrase,
        (label,),
    )
    assert item.source == query
    assert item.span == (
        query.index(phrase),
        query.index(phrase) + len(phrase),
    )


@pytest.mark.parametrize(
    ("query", "labels"),
    [
        ("北岸中心發布的潮位", ["北岸中心股份有限公司", "北岸中心有限公司"]),
        ("北岸中心發布的潮位", ["北岸中心股份有限公司", "北岸中心"]),
        ("找台北市政府發布的空氣品質", ["台北市政府", "臺北市政府"]),
        ("published by Bay Lab", ["Bay Lab", "BAY LAB"]),
        ("published by Bay Lab or East Lab", ["Bay Lab", "East Lab"]),
        ("published by Bay Lab or East Lab", ["Bay Lab"]),
        ("published by Bay Lab and East Lab", ["Bay Lab", "East Lab"]),
        ("published by EastBay Lab", ["Bay Lab"]),
        ("published by theBay Lab", ["Bay Lab"]),
        ("published by East Bay Lab", ["Bay Lab"]),
        ("published by Bay Lab West", ["Bay Lab"]),
        ("臺南市政府或中央研究院發布的潮位", ["臺南市政府", "中央研究院"]),
        ("臺南市政府或中央研究院發布的潮位", ["中央研究院"]),
        ("published by Bay Labs", ["Bay Lab"]),
        ("published by Bay Lab_2", ["Bay Lab"]),
        ("published by Unknown", ["published by", "Bay Lab"]),
        ("published by Academia Sinica", ["中央研究院"]),
        ("published by Bay Lab", []),
        ("published by Bay Lab", ["Bay Lab", "Bay Lab有限公司"]),
        ("published by Bay Lab", ["Bay Lab East"]),
        ("環保署發布的空污", ["環境部"]),
        ("臺南市政府發布的潮位", ["臺南"]),
    ],
)
def test_unresolved_publisher_keeps_the_notice(query, labels):
    original = read_mentions(query)
    (item,) = original
    assert item.field == "other"
    found = read_mentions(query, publisher_labels=labels)
    assert found == original
    result = apply_roles(
        SearchState(), found, {"1": "include"}, "潮位", "new_search"
    )
    assert result.state.publisher is None
    assert result.placed == {"1": "notice"}
    assert item.text in result.notices[0]


@pytest.mark.parametrize(
    "query",
    [
        "生態檢核資料",
        "生態檢核發布的資料",
        "history of Bay Lab",
        "soil from Bay Lab",
        "《published by Bay Lab》",
        "《臺南市政府發布的潮位》",
        "2020 年發布的資料",
        "去年台北市政府發布的空氣品質，花蓮，CSV",
        "clear the publisher filter",
    ],
)
def test_only_a_surviving_publisher_phrase_uses_labels(query):
    labels = ["Bay Lab", "臺南市政府", "臺北市政府"]
    assert read_mentions(
        query, CLOCK, publisher_labels=labels
    ) == read_mentions(query, CLOCK)


@pytest.mark.parametrize(
    ("query", "phrase", "label"),
    [
        ("找台大發布的資料", "台大發布", "國立臺灣大學 (臺大)"),
        ("由ODC提供的資料", "由ODC提供", "Ocean Data Center (ODC)"),
        (
            "找Ocean Data Center出版的海流",
            "Ocean Data Center出版",
            "Ocean Data Center (ODC)",
        ),
        (
            "找臺南市文化局提供的資料",
            "臺南市文化局提供",
            "臺南市文化局 Tainan Culture Bureau",
        ),
        (
            "找北岸海洋觀測站發布的潮位",
            "北岸海洋觀測站發布",
            "北岸海洋觀測站 North Coast Station",
        ),
    ],
)
def test_known_spelling_before_a_verb_keeps_the_whole_span(
    query, phrase, label
):
    names = names_from_labels([label, "文化局", "觀測站"])
    (item,) = read_mentions(query, publisher_names=names)
    assert item.field == "publisher"
    assert item.values == (label,)
    assert item.text == phrase
    assert query[slice(*item.span)] == phrase


@pytest.mark.parametrize(
    "query",
    [
        "找台大或ODC發布的資料",
        "找台大、ODC發布的資料",
        "找《台大發布的資料》",
        "找「台大」發布的資料",
        "找台大校園樹木",
        "找XODC發布的資料",
        "找另一個ODC提供的資料",
        "找台大發布或ODC提供的資料",
        "Find tides published by ODC or 台大",
    ],
)
def test_publisher_stays_open_for_topics_quotes_and_alternatives(query):
    names = names_from_labels(
        ["國立臺灣大學 (台大)", "Ocean Data Center (ODC)"]
    )
    assert not any(
        m.field == "publisher"
        for m in read_mentions(query, publisher_names=names)
    )


def test_refusal_before_a_short_name_cannot_include_the_publisher():
    names = names_from_labels(["國立臺灣大學 (台大)"])
    found = read_mentions("不要台大發布的資料", publisher_names=names)
    (item,) = found
    assert item.cue == "undecided"
    assert "include" not in allowed_roles(item, SearchState())
    result = apply_roles(
        SearchState(), found, {"1": "include"}, "校園", "new_search"
    )
    assert result.state.publisher is None


def test_publisher_beside_a_date_place_and_format():
    query = "去年，台北市政府發布的空氣品質，花蓮，CSV"
    found = read_mentions(query, CLOCK, publisher_labels=["臺北市政府"])
    assert [(m.field, m.text) for m in found] == [
        ("time", "去年"),
        ("publisher", "台北市政府發布"),
        ("place", "花蓮"),
        ("formats", "CSV"),
    ]
    for item in found:
        assert query[slice(*item.span)] == item.text


@pytest.mark.parametrize(
    "query",
    [
        "雨量，水利署發布，CSV",
        "雨量，水利署發布，臺北",
        "雨量，不要水利署發布，2020年",
        "雨量，排除水利署發布，CSV",
    ],
)
def test_a_condition_after_a_comma_keeps_the_publisher(query):
    first, second = read_mentions(query, publisher_labels=["水利署"])
    assert (first.field, first.values) == ("publisher", ("水利署",))
    assert second.field in {"formats", "place", "time"}


@pytest.mark.parametrize("joined", ["、", "，或", "和", " 或 "])
def test_a_list_after_the_verb_keeps_the_publishers_open(joined):
    found = read_mentions(
        f"水利署發布{joined}臺南市政府的雨量",
        publisher_labels=["水利署", "臺南市政府"],
    )
    assert not any(item.field == "publisher" for item in found)


def test_publisher_label_can_include_a_comma_and_a_place():
    name = "Department of Health, Taipei City Government"
    query = f"datasets published by {name}"
    (item,) = read_mentions(
        query, publisher_labels=["Department of Health", name]
    )
    assert item.values == (name,)
    assert item.text == f"published by {name}"


def test_each_publisher_phrase_uses_the_same_catalog():
    query = "published by Bay Lab, not issued by East Lab"
    found = read_mentions(
        query, publisher_labels=iter(["Bay Lab", "East Lab"])
    )
    assert [item.values for item in found] == [("Bay Lab",), ("East Lab",)]
    assert found[1].cue == "undecided"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("2016 年前後", ("2016 年", (), "")),
        ("before and after 2016", ("2016", (), "")),
        ("2023 年", ("2023 年", ("2023", "2023"), "")),
        ("2023 年第一季", ("2023 年第一季", ("2023-01", "2023-03"), "")),
        ("2020 到 2022 年", ("2020 到 2022 年", ("2020", "2022"), "")),
        ("2004到2009年的蛙類", ("2004到2009年", ("2004", "2009"), "")),
        (
            "2021年4月到6月的花期",
            ("2021年4月到6月", ("2021-04", "2021-06"), ""),
        ),
        (
            "owl counts from May 2011 to July 2012",
            ("May 2011 to July 2012", ("2011-05", "2012-07"), ""),
        ),
        ("民國92年至95年茶園", ("民國92年至95年", ("2003", "2006"), "")),
        # The state holds a range in time order, however it is written.
        ("2009到2004年的蛙類", ("2009到2004年", ("2004", "2009"), "")),
        (
            "ibis, 2009 backwards to 2004",
            ("2009 backwards to 2004", ("2004", "2009"), ""),
        ),
        ("2009 回溯到 2004", ("2009 回溯到 2004", ("2004", "2009"), "")),
        (
            "2009 年底往回看到 2004 年初",
            ("2009 年底往回看到 2004 年", ("2004", "2009"), ""),
        ),
        (
            "2012年5月到2012年2月",
            ("2012年5月到2012年2月", ("2012-02", "2012-05"), ""),
        ),
        ("2004年底到2009年初", ("2004年底到2009年", ("2004", "2009"), "")),
        (
            "2004年底到2007年中到2009年初",
            ("2004年底到2007年中到2009年", ("2004", "2009"), ""),
        ),
        ("2012年至今的蝙蝠", ("2012年至今", ("2012", "2025-06-18"), "")),
        ("從2012年到現在", ("2012年到現在", ("2012", "2025-06-18"), "")),
        ("bats 2012 to now", ("2012 to now", ("2012", "2025-06-18"), "")),
        ("2025 to now", ("2025 to now", ("2025", "2025-06-18"), "")),
        ("2025年至今", ("2025年至今", ("2025", "2025-06-18"), "")),
        (
            "this month to today",
            ("this month to today", ("2025-06", "2025-06-18"), ""),
        ),
        (
            "2024 to 2025 to now",
            ("2024 to 2025 to now", ("2024", "2025-06-18"), ""),
        ),
        (
            "2025 to 2024 to 2023",
            ("2025 to 2024 to 2023", ("2023", "2025"), ""),
        ),
        (
            "2025 to 2023 to 2024",
            ("2025 to 2023 to 2024", ("2023", "2025"), ""),
        ),
        (
            "2025 to 2025-01",
            ("2025 to 2025-01", ("2025", "2025-01"), ""),
        ),
        (
            "2025-06-18 to 2025-06-01",
            ("2025-06-18 to 2025-06-01", ("2025-06-01", "2025-06-18"), ""),
        ),
        ("１８５０年的地圖", ("1850年", ("1850", "1850"), "")),
        ("1899 to 1901 owls", ("1899 to 1901", ("1899", "1901"), "")),
        # Only the ROC calendar explains 104年 and 106年.
        ("104年的蜂箱", ("104年", ("2015", "2015"), "")),
        ("106年9月以後的花期", ("106年9月", ("2017-09", "2017-09"), "from")),
        ("104到106年茶園", ("104到106年", ("2015", "2017"), "")),
        ("104-106年茶園", ("104-106年", ("2015", "2017"), "")),
        ("民國104-106年茶園", ("民國104-106年", ("2015", "2017"), "")),
        # Fewer digits may count years, so the user has to name the calendar.
        ("20年的花期紀錄", ("20年", (), "")),
        # 那 opens the question here.
        ("那2016年呢", ("2016年", ("2016", "2016"), "")),
        ("那麼106年的呢", ("106年", ("2017", "2017"), "")),
        # The number names an age here, not a year.
        ("千年神木", ("千年", (), "")),
        ("民國九十九年內", ("民國九十九年", ("2010", "2010"), "")),
        ("去年的10月茶園", ("去年的10月", ("2024-10", "2024-10"), "")),
        (
            "hives last year in October",
            ("last year in October", ("2024-10", "2024-10"), ""),
        ),
        (
            "hives, October of last year",
            ("October of last year", ("2024-10", "2024-10"), ""),
        ),
        # A short end year belongs to the century of the first year.
        ("2007–16 的蛙類", ("2007–16", ("2007", "2016"), "")),
        ("2007-16 的蛙類", ("2007-16", (), "")),
        ("2007 到 16 年的蛙類", ("2007 到 16 年", ("2007", "2016"), "")),
        ("owls 1996 to 98", ("1996 to 98", ("1996", "1998"), "")),
        ("1624-62 的古地圖", ("1624-62", ("1624", "1662"), "")),
        ("一六六一年的砲臺", ("一六六一年", ("1661", "1661"), "")),
        ("明治28年的地圖", ("明治28年", ("1895", "1895"), "")),
        ("maps from the 1870s", ("1870s", ("1870", "1879"), "")),
        ("May of 1874", ("May of 1874", ("1874-05", "1874-05"), "")),
        # Old maps are from 1623 on. Before 1600, a number is no condition.
        ("1600 年的地圖", ("1600 年", ("1600", "1600"), "")),
        ("1599 年的地圖", ("1599 年", (), "")),
        ("1500年的紅檜", ("1500年", (), "")),
        ("top 1000 companies", ("1000", (), "")),
        # This may also be a month.
        ("2007-09 的蛙類", ("2007-09", ("2007-09", "2007-09"), "")),
        ("1990年代的地圖", ("1990年代", ("1990", "1999"), "")),
        ("90年代的地圖", ("90年代", (), "")),
        ("change the end to 2012", ("2012", ("2012", "2012"), "end")),
        ("結束年份改成 2012", ("2012", ("2012", "2012"), "end")),
        ("開始年份改成 2006", ("2006", ("2006", "2006"), "start")),
        ("結束年是2012", ("2012", ("2012", "2012"), "end")),
        ("make 2006 the start", ("2006", ("2006", "2006"), "start")),
        ("the end of 2012", ("2012", ("2012", "2012"), "")),
        ("取消 2012 年的時間限制", ("2012 年", ("2012", "2012"), "remove")),
        ("2016年以後的潮間帶", ("2016年", ("2016", "2016"), "from")),
        ("from 2016", ("2016", ("2016", "2016"), "")),
        ("tide data from 2016", ("2016", ("2016", "2016"), "")),
        ("kelp surveys before 2013", ("2013", ("2013", "2013"), "until")),
        ("2017年底前的蝙蝠", ("2017年", ("2017", "2017"), "unclear_bound")),
        # An open end without a word for it.
        ("2012+ 的蝙蝠", ("2012", ("2012", "2012"), "unclear_bound")),
        ("bats, 2012-", ("2012", ("2012", "2012"), "unclear_bound")),
        ("~2012 的蝙蝠", ("2012", ("2012", "2012"), "unclear_bound")),
        ("2012 至今的蝙蝠", ("2012 至今", ("2012", "2025-06-18"), "")),
        # The new period replaces both ends.
        ("改成 2012", ("2012", ("2012", "2012"), "whole")),
        ("change it to 2012", ("2012", ("2012", "2012"), "whole")),
        ("縮到 2012", ("2012", ("2012", "2012"), "unclear_bound")),
        ("不要2014年的", ("2014年", ("2014", "2014"), "exclude")),
        ("《2006年植被圖》", ("2006年", ("2006", "2006"), "topic")),
        ("2019年上半年螢火蟲", ("2019年上半年", ("2019-01", "2019-06"), "")),
        # Publication dates are no coverage condition.
        ("2018年發布的苔蘚名錄", ("2018年", (), "")),
        ("95年的茶園", ("95年", (), "")),
    ],
)
def test_reads_civil_periods(query, expected):
    text, values, cue = expected
    assert read(query) == [("time", text, values, cue)]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("近三年", ("近三年", ("2022-06-18", "2025-06-18"), "")),
        ("找上一 年度的河川水質資料", ("上一 年度", ("2024", "2024"), "")),
        ("找下一年度的河川水質資料", ("下一年度", ("2026", "2026"), "")),
        ("上一年度第一季", ("上一年度第一季", ("2024-01", "2024-03"), "")),
        ("上一年度 Q1", ("上一年度 Q1", ("2024-01", "2024-03"), "")),
        ("本年度第一季", ("本年度第一季", ("2025-01", "2025-03"), "")),
        ("去年的蜂箱", ("去年", ("2024", "2024"), "")),
        ("去年10月的蜂箱", ("去年10月", ("2024-10", "2024-10"), "")),
        ("前年到去年的蜂箱", ("前年到去年", ("2023", "2024"), "")),
        ("hives since last year", ("last year", ("2024", "2024"), "from")),
        ("上個月的蜂箱", ("上個月", ("2025-05", "2025-05"), "")),
        ("昨天的蜂箱", ("昨天", ("2025-06-17", "2025-06-17"), "")),
        ("近五年的蜂箱", ("近五年", ("2020-06-18", "2025-06-18"), "")),
        ("本週的蜂箱", ("本週", ("2025-06-16", "2025-06-22"), "")),
        ("五年內的蜂箱", ("五年內", ("2020-06-18", "2025-06-18"), "")),
        ("這三年的蜂箱", ("這三年", ("2022-06-18", "2025-06-18"), "")),
        (
            "hives in the past decade",
            ("past decade", ("2015-06-18", "2025-06-18"), ""),
        ),
        ("去年到2018年的蜂箱", ("去年到2018年", ("2018", "2024"), "")),
        # Neither is the last three years.
        ("近三年以前的蜂箱", ("近三年", (), "until")),
        ("近三年半的蜂箱", ("近三年", (), "")),
        ("past 3 fiscal years", ("past 3 fiscal years", (), "")),
        # 民國110年內 names a year.
        ("民國110年內", ("民國110年", ("2021", "2021"), "")),
        ("民國 98 年內的蜂箱", ("民國 98 年", ("2009", "2009"), "")),
        ("110年內的蜂箱", ("110年內", (), "")),
        ("大前年的蜂箱", ("大前年", ("2022", "2022"), "")),
        (
            "hives, previous three years",
            ("previous three years", ("2022-06-18", "2025-06-18"), ""),
        ),
        (
            "hives from a year ago",
            ("a year ago", ("2024", "2024"), ""),
        ),
        (
            "hives the year before last",
            ("the year before last", ("2023", "2023"), ""),
        ),
        ("hives this current year", ("current year", ("2025", "2025"), "")),
        (
            "hives within 4 yrs",
            ("within 4 yrs", ("2021-06-18", "2025-06-18"), ""),
        ),
        ("最近的蜂箱", ("最近", (), "")),
        ("近幾年的蜂箱", ("近幾年", (), "")),
        ("hives, past few years", ("past few years", (), "")),
        ("農曆三月初三的廟會", ("農曆三月初三", (), "lunar")),
    ],
)
def test_resolves_relative_periods_from_the_callers_clock(query, expected):
    text, values, cue = expected
    assert read(query) == [("time", text, values, cue)]


@pytest.mark.parametrize(
    ("period", "values"),
    [
        ("2023 年 3 月到 5 月", ("2023-03", "2023-05")),
        ("2023 年第一季", ("2023-01", "2023-03")),
        ("2024 年 2 月 29 日", ("2024-02-29", "2024-02-29")),
        ("2022 年到 2023 年", ("2022", "2023")),
        ("前一週", ("2025-06-09", "2025-06-15")),
        ("上一年度第一季", ("2024-01", "2024-03")),
        ("上一年度（第一季）", ("2024-01", "2024-03")),
    ],
)
def test_a_period_beside_a_subject_keeps_both_ends(period, values):
    ((field, _, actual, cue),) = read(f"找{period}的河川水質資料")
    assert (field, actual, cue) == ("time", values, "")


@pytest.mark.parametrize("period", ["{}起至 {}止", "從{} 到 {}", "自{} 至 {}"])
def test_written_day_ranges_keep_both_ends(period):
    start, end = "2022 年 1 月 1 日", "2023 年 12 月 31 日"
    query = f"找{period.format(start, end)}的河川水質資料"
    ((field, _, values, cue),) = read(query)
    assert (field, values, cue) == ("time", ("2022-01-01", "2023-12-31"), "")


ROLLING = ("最近", "近期", "過去", "近")
ENGLISH_ROLLING = ("past ", "last ", "recent ")


@pytest.mark.parametrize("sentence", ["{}", "{} 的蜂箱", "hives, {}"])
@pytest.mark.parametrize(
    ("periods", "expected"),
    [
        (
            "今年|本年度|今年度|this year|this calendar year",
            ("2025", "2025"),
        ),
        (
            "去年|上一個年度|前一個年度|上一年度|上年度|去年度|前一年度"
            "|last year|previous year|last calendar year",
            ("2024", "2024"),
        ),
        ("前年", ("2023", "2023")),
        ("下一年度|下年度", ("2026", "2026")),
        ("三年前|three years ago", ("2022", "2022")),
        ("12 年前", ("2013", "2013")),
        ("本月|這個月|this month", ("2025-06", "2025-06")),
        ("上個月|上月|上一個月|前一個月|last month", ("2025-05", "2025-05")),
        ("本週|本周|this week", ("2025-06-16", "2025-06-22")),
        ("上週|上周|前一週|前1周|last week", ("2025-06-09", "2025-06-15")),
        ("今天|today", ("2025-06-18", "2025-06-18")),
        ("昨天|yesterday", ("2025-06-17", "2025-06-17")),
        ("前天", ("2025-06-16", "2025-06-16")),
        ("第一季", ("2025-01", "2025-03")),
        ("Q2", ("2025-04", "2025-06")),
        ("第 3 季", ("2025-07", "2025-09")),
        ("q4", ("2025-10", "2025-12")),
        ("上半年", ("2025-01", "2025-06")),
        ("下半年", ("2025-07", "2025-12")),
        (
            [word + "3年" for word in ROLLING]
            + [word + "3 years" for word in ENGLISH_ROLLING],
            ("2022-06-18", "2025-06-18"),
        ),
        (
            [word + "兩個月" for word in ROLLING]
            + [word + "two months" for word in ENGLISH_ROLLING],
            ("2025-04-18", "2025-06-18"),
        ),
        (
            [word + "四週" for word in ROLLING]
            + [word + "4 weeks" for word in ENGLISH_ROLLING],
            ("2025-05-22", "2025-06-18"),
        ),
        (
            [word + "10天" for word in ROLLING]
            + [word + "10 days" for word in ENGLISH_ROLLING],
            ("2025-06-09", "2025-06-18"),
        ),
        ("今年截至今天|今年至今|year to date", ("2025-01-01", "2025-06-18")),
        ("本月至今|month-to-date", ("2025-06-01", "2025-06-18")),
        ("本週截至今天|本周至今|week to date", ("2025-06-16", "2025-06-18")),
        (
            "從去年到現在|from last year to now|from last year to the present",
            ("2024-01-01", "2025-06-18"),
        ),
        (
            "從前年至今|from two years ago through present",
            ("2023-01-01", "2025-06-18"),
        ),
    ],
)
def test_relative_periods_end_where_the_clock_says(
    periods, sentence, expected
):
    if isinstance(periods, str):
        periods = periods.split("|")
    for period in periods:
        ((field, text, values, _),) = read(sentence.format(period))
        assert (field, text, values) == ("time", period, expected)


# The last characters of most of these also start a count: 上3年, 近3年.
@pytest.mark.parametrize(
    "before",
    [
        "加上",
        "留下",
        "剩下",
        "目前",
        "接近",
        "附近",
        "超過",
        "除去",
        "大約",
        "看",
        "改成",
        "CO2",
        "PM2.5",
    ],
)
@pytest.mark.parametrize(
    ("period", "values"),
    [
        ("去年", ("2024", "2024")),
        ("本年度", ("2025", "2025")),
        ("去年10月", ("2024-10", "2024-10")),
        ("上個月", ("2025-05", "2025-05")),
        ("昨天", ("2025-06-17", "2025-06-17")),
        ("第一季", ("2025-01", "2025-03")),
        (" last year ", ("2024", "2024")),
    ],
)
def test_words_before_a_relative_period_keep_its_value(before, period, values):
    read_as = {text: found for _, text, found, _ in read(before + period)}
    assert read_as[period.strip()] == values


@pytest.mark.parametrize("scale", ["1:5000", "1：2000", "1 : 10000"])
def test_map_scale_stays_in_the_topic_beside_a_year(scale):
    query = f"找{scale}地形圖，2024年"
    assert read(query) == [("time", "2024年", ("2024", "2024"), "")]
    assert read(scale) == []


def test_a_number_after_a_relative_day_is_no_part_of_it():
    expected = [("time", "昨天", ("2025-06-17", "2025-06-17"), "")]
    assert read("昨天100筆蜂箱") == expected


@pytest.mark.parametrize(
    ("query", "values"),
    [
        ("三年前的第一季", [("2022-01", "2022-03")]),
        # The other year already in the message may own the quarter.
        ("Q3 of last year", [(), ("2024", "2024")]),
        ("第三季，2019年", [(), ("2019", "2019")]),
        ("第二季不要第三季", [("2025-04", "2025-06"), ("2025-07", "2025-09")]),
    ],
)
def test_a_quarter_takes_the_clock_year_only_without_another(query, values):
    assert [item[2] for item in read(query)] == values


@pytest.mark.parametrize(
    ("query", "text", "values"),
    [
        ("改成第二季", "第二季", ("2016-04", "2016-06")),
        ("Q3 only", "Q3", ("2016-07", "2016-09")),
        ("只要3月的", "3月", ("2016-03", "2016-03")),
        ("改成十二月", "十二月", ("2016-12", "2016-12")),
        ("3月到5月", "3月到5月", ("2016-03", "2016-05")),
        ("only March", "March", ("2016-03", "2016-03")),
        ("May to July", "May to July", ("2016-05", "2016-07")),
        ("2020年3月", "2020年3月", ("2020-03", "2020-03")),
        ("去年3月", "去年3月", ("2024-03", "2024-03")),
    ],
)
def test_a_part_of_a_year_takes_the_year_in_force(query, text, values):
    (mention,) = read_mentions(query, CLOCK, "2016")
    assert (mention.text, mention.values) == (text, values)


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("不要 ZIP 和 SHP", ["exclude", "exclude"]),
        ("只要 CSV，不要 ZIP、SHP", ["", "exclude", "exclude"]),
        ("no ZIP or SHP", ["exclude", "exclude"]),
        ("副檔名不要 a、b", ["exclude", "exclude"]),
        ("雨量 CSV、PDF、JSON 不要", ["exclude"] * 3),
        ("CSV 或 PDF 都不需要", ["exclude"] * 2),
        ("neither CSV nor PDF", ["exclude"] * 2),
        (".zip 和 .rar 都不要", ["exclude"] * 2),
        ("CSV 格式的不要", ["exclude"]),
        ("JSON 檔案請排除", ["exclude"]),
        # The comma ends the list.
        ("不要 ZIP，CSV 就好", ["exclude", ""]),
        ("要 CSV 和 PDF，不要 ZIP", ["", "", "exclude"]),
        ("要 CSV，PDF 不要", ["", "exclude"]),
        # Or it continues the list. Only 都 tells, or else the planner.
        ("no CSV, PDF or ZIP", ["exclude", *["unclear_refusal"] * 2]),
        ("CSV, PDF 都不要", ["exclude", "exclude"]),
        (
            "CSV, PDF and ZIP are not needed",
            ["unclear_refusal", "exclude", "exclude"],
        ),
        # 不要…以外的 asks for these formats.
        ("不要 ZIP 以外的", [""]),
        ("不要 ZIP 和 SHP 以外的", ["", ""]),
        ("不用排除 ZIP 了", ["remove"]),
        ("別再排除 ZIP", ["remove"]),
    ],
)
def test_an_exclusion_covers_the_whole_list(query, cues):
    assert [mention.cue for mention in read_mentions(query)] == cues


@pytest.mark.parametrize(
    "query", ["取消格式排除", "Clear the required formats"]
)
def test_half_of_a_file_limit_has_no_values(query):
    assert read(query) == [("other", query, (), "")]


def test_a_month_has_no_values_without_a_year_in_force():
    assert read("3月的油桐花") == [("time", "3月", (), "")]
    assert read_mentions("may I see owls", CLOCK, "2016") == ()


@pytest.mark.parametrize(
    "period",
    [
        "上一年",
        "隔年",
        "上一季",
        "近半年",
        "近兩三年",
        "過去三至五年",
        "十多年來",
        "數十年來",
        "幾年前",
        "年初",
        "上學期",
        "九〇年代",
        "21世紀",
        "last quarter",
        "the year before",
        "a century ago",
        "last couple of years",
        "last twenty years",
        "last summer",
        "80s",
        "21st century",
    ],
)
@pytest.mark.parametrize("sentence", ["{} 的蜂箱", "hives, {}"])
def test_a_period_without_a_known_value_still_has_a_number(period, sentence):
    assert read(sentence.format(period)) == [("time", period, (), "")]


@pytest.mark.parametrize(
    "period", ["去年", "昨天", "last year", "year to date"]
)
@pytest.mark.parametrize("sentence", ["比較{}的蜂箱", "compared with {}"])
def test_a_period_to_compare_with_is_no_restriction(period, sentence):
    assert read(sentence.format(period)) == [("time", period, (), "")]


@pytest.mark.parametrize(
    "query",
    [
        "找第一個流域監測站的紀錄",
        "找第一個流域監測站的紀錄就好",
        "年報",
        "同年級學生的身高",
        "年齡結構",
        "這次年會的議程",
        "四季的花",
        "百年老店",
        "first-year students",
        "a 5-year plan",
        "half-life of isotopes",
        "this area",
    ],
)
def test_a_word_like_a_period_is_no_condition(query):
    assert read(query) == []


@pytest.mark.parametrize(
    "query", ["2018、2012 之間", "範圍 2018 2012", "2018 → 2012"]
)
def test_two_separate_dates_may_be_the_ends_of_one_period(query):
    assert read(query) == [
        ("time", "2018", ("2018", "2018"), "unclear_bound"),
        ("time", "2012", ("2012", "2012"), "unclear_bound"),
    ]


@pytest.mark.parametrize(
    ("query", "name", "values"),
    [
        ("有 Excel 的蛾類", "Excel", ("XLSX",)),
        ("moth counts in Excel", "Excel", ("XLSX",)),
        ("an Excel spreadsheet", "Excel", ("XLSX",)),
        # The live reader gives these the formats of any spreadsheet.
        ("蛾類的試算表", "試算表", ("CSV", "XLSX")),
        # The more specific name wins.
        ("蛾類的 Excel 試算表", "Excel 試算表", ("XLSX",)),
        ("moth spreadsheets", "spreadsheets", ("CSV", "XLSX")),
        ("能用 SPSS 開的問卷", "SPSS", ()),
        ("MATLAB files", "MATLAB", ()),
        ("Google Earth 檔", "Google Earth", ()),
        ("Parquet files", "Parquet", ()),
        ("要壓縮檔", "壓縮檔", ()),
    ],
)
def test_reads_programs_that_name_a_file_format(query, name, values):
    assert read(query) == [("formats", name, values, "")]


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("不取消格式限制", "formats"),
        ("不要取消格式限制", "formats"),
        ("不可以取消格式限制", "formats"),
        ("沒有要取消格式限制", "formats"),
        ("請不要把格式限制拿掉", "formats"),
        ("不清除年份條件", "time"),
        ("don't remove the format filter", "formats"),
        ("不可以取消發布者限制", "publisher"),
    ],
)
def test_a_negated_waiver_keeps_the_limit(query, field):
    ((*kept, _, cue),) = read(query)
    assert kept[0] == field and cue == "keep"


@pytest.mark.parametrize(
    ("query", "fields"),
    [
        ("改查水獺，年份照舊", ["time"]),
        ("改查水獺，沿用原本的年份", ["time"]),
        ("改查水獺，年份和格式維持不變", ["formats", "time"]),
        ("改查水獺，同一個地區", ["place"]),
        ("改查水獺，資料類型不變", ["data_type"]),
        ("主題換成水獺，其他不變", ["all"]),
        ("水獺，跟之前一樣", ["all"]),
        ("same years, but otters", ["time"]),
        ("switch to otters but keep the format", ["formats"]),
        ("otters with the same filters", ["all"]),
        ("水質保留", []),
        ("森林面積不變", []),
        ("文化保留區", []),
        ("keep bees", []),
        ("不用保留年份", []),
        ("其他格式", []),
    ],
)
def test_reads_the_limits_that_the_message_keeps(query, fields):
    assert [(item[0], item[3]) for item in read(query)] == [
        (field, "keep") for field in fields
    ]


@pytest.mark.parametrize(
    "query", ["取消格式限制", "不要限制格式", "可不可以取消格式限制"]
)
def test_a_waiver_names_its_field(query):
    waiver = query.removeprefix("可不可以")
    assert read(query) == [("formats", waiver, (), "any")]


@pytest.mark.parametrize(
    ("query", "fields"),
    [
        ("格式限制都取消", ["formats"]),
        ("no limits on format", ["formats"]),
        ("條件都取消", ["all"]),
        ("no limits", ["all"]),
        ("取消所有條件", ["all"]),
        ("any time and any format", ["time", "formats"]),
        ("不限年份和格式", ["formats", "time"]),
    ],
)
def test_a_waiver_of_one_field_is_no_waiver_of_all(query, fields):
    assert [item[0] for item in read(query)] == fields


@pytest.mark.parametrize(
    "query", ["不論有沒有 CSV 都可以", "whether or not there is a CSV"]
)
def test_an_optional_format_can_not_become_a_filter(query):
    assert read(query) == [("formats", "CSV", ("CSV",), "optional")]
    (mention,) = read_mentions(query)
    assert set(allowed_roles(mention, SearchState())) == {"topic", "unsure"}


@pytest.mark.parametrize("period", ["2024年1月至3月", "2024年1至3月"])
@pytest.mark.parametrize("separator", ["，", ", ", "、"])
def test_a_shared_end_month_leaves_the_next_year_free(period, separator):
    items = read(f"{period}{separator}2025年也要")
    assert [item[1:3] for item in items] == [
        (period, ("2024-01", "2024-03")),
        ("2025年", ("2025", "2025")),
    ]


def test_an_exclusion_stays_at_its_own_place():
    taipei = ("place", "Taipei", (f"county:{TAIPEI}",), "")
    new = ("place", "New Taipei City", (f"county:{NEW_TAIPEI}",), "exclude")
    assert read("Taipei, not New Taipei City") == [taipei, new]
    assert read("Taipei, not Taipei City Government data") == [taipei]
    assert read("New Taipei City, not Taipei") == [
        (*new[:3], ""),
        (*taipei[:3], "exclude"),
    ]
    assert read("Taipei, not New Taipei City, not Taipei") == [
        (*taipei[:3], "exclude"),
        new,
    ]
    assert read("exclude Taipei, include New Taipei City") == [
        ("place", "Taipei", (f"county:{TAIPEI}",), "exclude"),
        ("place", "New Taipei City", (f"county:{NEW_TAIPEI}",), ""),
    ]
    assert read("不要新北市板橋區的公廁")[0][3] == "exclude"
    for query in (
        "stops in Taipei, not Taipei City Government reports",
        "台北的站牌，不要台北市政府發布的",
    ):
        assert read(query)[0][3] == ""
    # The name also stands before the exclusion.
    assert [item[3] for item in read("花蓮或宜蘭的公廁，不要花蓮")] == [
        "exclude",
        "",
    ]


@pytest.mark.parametrize("years", [("2015", "2019"), ("2019", "2015")])
def test_two_dates_in_two_clauses_are_not_one_range(years):
    query = "{} report on back pain, {} survey".format(*years)
    assert [item[1] for item in read(query)] == [*years]


@pytest.mark.parametrize(
    "period",
    [
        "2020年前五年",
        "2020 年之前五年",
        "2020年以後兩年",
        "2024年8月1日前三天",
        "2024-08-01 前一週",
        "2024年8月後 3 個月",
    ],
)
def test_a_count_from_a_date_is_not_an_open_period(period):
    assert read(f"找{period}的雨量") == [("time", period, (), "")]


def test_a_number_after_an_open_bound_can_belong_to_the_topic():
    (date,) = read("2020年前 3 號測站的雨量")
    assert date == ("time", "2020年", ("2020", "2020"), "until")


@pytest.mark.parametrize(
    ("query", "period", "values"),
    [
        ("再加上 2020 年", "2020 年", ("2020", "2020")),
        ("再加上 2008 年至 2009 年", "2008 年至 2009 年", ("2008", "2009")),
    ],
)
def test_added_years_are_dates_and_not_a_number_of_years(
    query, period, values
):
    ((field, *found, _),) = read(query)
    assert (field, *found) == ("time", period, values)


@pytest.mark.parametrize(
    "query",
    [
        "from 2019, please",
        "Anything from the year 2019",
        "2019 - all formats",
        "Taiwan – 2019",
        "從 2019 年的資料裡找",
    ],
)
def test_a_single_year_is_not_an_open_period(query):
    (year,) = [item for item in read(query) if item[0] == "time"]
    assert year[2:] == (("2019", "2019"), "")


@pytest.mark.parametrize(
    "query", ["2019-", "～2019", "從 2019 年", "from 2019 on"]
)
def test_a_direction_without_an_end_is_left_to_the_planner(query):
    ((_, _, values, cue),) = read(query)
    assert (values, cue) == (("2019", "2019"), "unclear_bound")


@pytest.mark.parametrize("period", ["2010-2015", "2019"])
@pytest.mark.parametrize(
    "wording",
    [
        "別給我{}的雨量",
        "除了{}都可以",
        "雨量，不是{}的",
        "雨量，扣掉{}",
        "我不想看{}的",
        "我沒有要{}的雨量",
        "雨量，{}的我不需要",
        "雨量，{}的拿掉",
        "anything but {}",
        "nothing from {}",
        "no data from {}",
        "apart from {}",
        "{} is not what I want",
    ],
)
def test_a_negated_period_cannot_be_applied(wording, period):
    dates = [item for item in read(wording.format(period)) if item[2]]
    assert [item[3] for item in dates] == ["exclude"]


@pytest.mark.parametrize(
    "wording",
    [
        "是不是{}的",
        "有沒有{}的雨量",
        "為什麼沒有{}的",
        "差不多{}",
        "不過{}也行",
        "不要 PDF，{}",
        "無障礙設施 {}",
        "不動產交易 {}",
        "把{}的也算進去",
        "nothing but {}",
        "no PDF, {}",
    ],
)
def test_a_negation_of_something_else_leaves_the_period(wording):
    dates = [i for i in read(wording.format("2010-2015")) if i[0] == "time"]
    assert [item[3] for item in dates] == [""]


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("Use CSV instead of PDF", ["", "remove"]),
        ("CSV rather than PDF", ["", "exclude"]),
        ("用 CSV 取代 PDF", ["", "remove"]),
        ("用 CSV 代替 PDF", ["", "remove"]),
        ("CSV 而不是 PDF", ["", "exclude"]),
        ("是 CSV 不是 PDF", ["", "exclude"]),
        ("PDF 不要，改 CSV", ["exclude", ""]),
        ("PDF 替換成 CSV", ["", ""]),
        ("switch from PDF to CSV", ["", ""]),
        ("PDF 和 CSV 我都不想要", ["exclude"] * 2),
        ("PDF 就免了", ["exclude"]),
        # No rule reads this, so the planner decides.
        ("hide the PDF ones", ["unclear_refusal"]),
    ],
)
def test_a_format_that_nothing_rejects_cannot_be_excluded(query, cues):
    mentions = read_mentions(query)
    assert [item.cue for item in mentions] == cues
    for item in mentions:
        refusable = item.cue in {"exclude", "unclear_refusal"}
        assert ("exclude" in allowed_roles(item, SearchState())) == refusable


@pytest.mark.parametrize(
    ("query", "cue"),
    [
        ("雨量，截止到 2015 年", "until"),
        ("直到 2015 年的雨量", "until"),
        ("最晚到 2015 年的雨量", "until"),
        ("不能晚於 2015 年", "until"),
        ("到 2015 年底為止", "until"),
        ("至 2015 年止的雨量", "until"),
        ("2015 年（含）以前的雨量", "until"),
        ("2015 年(含當年)以後的雨量", "from"),
        ("2015 年止痛藥用量", ""),
        ("rainfall until the end of 2015", "until"),
        ("rainfall up to and including 2015", "until"),
        ("rainfall, not later than 2015", "until"),
        ("rainfall, nothing after 2015", "until"),
        ("rainfall, nothing before 2015", "from"),
        ("rainfall starting in 2015", "from"),
        ("rainfall ending in 2015", "until"),
    ],
)
def test_reads_an_open_end(query, cue):
    first, *_ = read(query)
    assert first[2:] == (("2015", "2015"), cue)


@pytest.mark.parametrize(
    ("query", "values"),
    [
        ("同年 8 月", ("2016-08", "2016-08")),
        ("那年的下半年", ("2016-07", "2016-12")),
        ("該年第三季", ("2016-07", "2016-09")),
        ("3 到 6 月", ("2016-03", "2016-06")),
        ("那年3-6月", ("2016-03", "2016-06")),
        ("August of that year", ("2016-08", "2016-08")),
        ("the second half of that year", ("2016-07", "2016-12")),
    ],
)
def test_a_part_of_that_year_takes_the_year_in_force(query, values):
    (mention,) = read_mentions(f"只看{query}", CLOCK, "2016")
    assert (mention.text, mention.values) == (query, values)
    # Without a year in force, nothing says which year is meant.
    (mention,) = read_mentions(f"只看{query}", CLOCK)
    assert (mention.text, mention.values) == (query, ())


@pytest.mark.parametrize(
    "query", ["2015 年不要 .zip", "2015 年 不要 ZIP 檔", "2015 年除了 .zip"]
)
def test_the_exclusion_of_a_file_leaves_the_period_beside_it(query):
    period, file = read(query)
    assert period[2:] == (("2015", "2015"), "")
    assert file[3] == "exclude"


def test_a_year_and_its_months_are_one_condition():
    period = ("time", "2015 年 3 到 6 月", ("2015-03", "2015-06"), "")
    assert read("2015 年 3 到 6 月的雨量") == [period]


@pytest.mark.parametrize("phrase", ["取消", "remove the "])
def test_reading_a_repeated_word_takes_linear_time(phrase):
    def read(length, ending):
        return [*lifted_fields(phrase + "的" * length + "非" + ending)]

    # Trying each way to split the run would cost 16 times as much.
    assert cost_ratio(read, 2_000, 8_000) < 8


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("環保署發布的空污資料", ["環保署發布"]),
        (
            "data published by the Forestry Bureau",
            ["published by the Forestry Bureau"],
        ),
        ("speed limit signs", []),
        ("土地使用限制", []),
    ],
)
def test_reads_conditions_that_the_state_cannot_hold(query, expected):
    assert read(query) == [("other", text, (), "") for text in expected]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("英文的資料", [("英文的資料", ("eng",), "")]),
        ("找中文的地圖", [("中文", ("zho",), "")]),
        ("想找英文的地震資料", [("英文", ("eng",), "")]),
        ("中文的公車站資料", [("中文", ("zho",), "")]),
        ("英文的拼字", []),
        ("請用英文回答地震資料的問題", []),
        ("datasets in English", [("datasets in English", ("eng",), "")]),
        # The catalog has no code for this one.
        ("日文資料", [("日文資料", (), "")]),
        ("取消語言限制", [("取消語言限制", (), "any")]),
        ("英文能力測驗", []),
        ("English education only", []),
        ("answer in English only", []),
        ("reply in English only", []),
        ("請用英文回答", []),
        ("請用中文", []),
        ("可以用英文嗎", []),
        ("in English please", []),
        ("用英文寫的資料", []),
        ("English only", [("English", ("eng",), "")]),
        ("in English only", [("English", ("eng",), "")]),
        ("只要英文的", [("英文", ("eng",), "")]),
        ("Chinese only", [("Chinese", ("zho",), "")]),
        ("只要中文的", [("中文", ("zho",), "")]),
        ("no English", [("English", ("eng",), "undecided")]),
    ],
)
def test_reads_the_language_of_a_dataset(query, expected):
    assert read(query) == [("language", *item) for item in expected]


@pytest.mark.parametrize(
    ("query", "language"),
    [
        ("English only, CSV", "English"),
        ("In English, CSV", None),
        ("In English only, CSV", "English"),
        ("只要英文的，CSV", "英文"),
        ("English spelling, CSV", None),
        ("英文拼字，CSV", None),
        ("reply in English only, CSV", None),
    ],
)
def test_language_beside_a_format(query, language):
    expected = [("language", language, ("eng",), "")] if language else []
    assert read(query) == [*expected, ("formats", "CSV", ("CSV",), "")]


@pytest.mark.parametrize(
    ("query", "phrase", "values"),
    [
        ("可以商用的蛙類照片", "可以商用", ("open",)),
        ("frog photos I can use commercially", "use commercially", ("open",)),
        ("can they be used commercially?", "used commercially", ("open",)),
        ("openly licensed frog photos", "openly licensed", ("open",)),
        # 非商業使用 is no 商業使用, and "non-commercial" is not commercial.
        ("非商業使用的蛙類照片", "非商業使用", ("open", "cc-by-nc-sa")),
        (
            "photos for non commercial use",
            "non commercial use",
            ("open", "cc-by-nc-sa"),
        ),
        # Its NC is no NetCDF file, and it is another licence than CC BY.
        ("CC BY-NC-SA 的蛙類照片", "CC BY-NC-SA", ("cc-by-nc-sa",)),
        ("frogs, cc-by-nc-sa 4.0", "cc-by-nc-sa 4.0", ("cc-by-nc-sa",)),
        ("frogs under CC-BY-SA", "CC-BY-SA", ("cc-by-sa",)),
        ("CC BY授權的蛙類照片", "CC BY", ("cc-by",)),
        ("CC BY 4.0 的蛙類照片", "CC BY 4.0", ("cc-by",)),
        # After a number, "cc by" is a unit, but not with a version.
        ("top 10 cc by 4.0 frogs", "cc by 4.0", ("cc-by",)),
        ("frogs under CC BY-SA 4.0", "CC BY-SA 4.0", ("cc-by-sa",)),
        ("public domain frogs", "public domain", ("pd", "cc-zero")),
        ("公有领域的蛙类照片", "公有领域", ("pd", "cc-zero")),
        (
            "Creative Commons Zero frogs",
            "Creative Commons Zero",
            ("cc-zero",),
        ),
        # The site has no such dataset, so only a notice can tell.
        ("CC BY-NC 的蛙類照片", "CC BY-NC", ()),
    ],
)
def test_reads_the_licence_of_a_dataset(query, phrase, values):
    assert read(query) == [("licence", phrase, values, "")]


@pytest.mark.parametrize(
    "query",
    [
        *("不限授權", "授權不限", "取消授權條款的限制", "不限授权"),
        *("any licence", "any license is fine", "no licence limit"),
    ],
)
def test_reads_that_the_licence_does_not_matter(query):
    assert [(item[0], item[3]) for item in read(query)] == [("licence", "any")]


@pytest.mark.parametrize(
    "query",
    [
        *("著作權登記統計", "商用車銷售量", "駕駛執照", "copyright cases"),
        *("driving licences", "commercially important fish"),
        # Here cc is a unit.
        *("5 cc by mouth", "dose of 10cc by weight", "650 CC by age"),
    ],
)
def test_reads_no_licence_in_a_subject(query):
    assert read(query) == []


@pytest.mark.parametrize(
    ("query", "phrase"),
    [
        ("可以下載的蛙類照片", "可以下載"),
        ("能直接下载的蛙类照片", "直接下载"),
        ("蛙類照片，要能下載", "能下載"),
        ("frog photos that I can download", "can download"),
        ("downloadable frog photos", "downloadable"),
        ("frog photos available for download", "available for download"),
    ],
)
def test_reads_that_files_must_be_there(query, phrase):
    assert read(query) == [("file_access", phrase, ("available",), "")]


def test_reads_that_files_cannot_be_downloaded():
    assert read("不能下載的蛙類照片") == [
        ("file_access", "能下載", ("available",), "undecided")
    ]


@pytest.mark.parametrize(
    "query", ["檔案下載量統計", "any files about frogs", "app download counts"]
)
def test_reads_no_file_access_in_a_subject(query):
    assert "file_access" not in {item[0] for item in read(query)}


@pytest.mark.parametrize("query", ["最新的蛙類", "最新蛙類資料"])
def test_reads_a_wish_for_the_newest_data_as_an_order(query):
    assert read(query) == [("other", "最新", (), "latest")]


@pytest.mark.parametrize(
    ("query", "bounds"),
    [
        ("March 15, 2024", ("2024-03-15",) * 2),
        ("June 1 2021", ("2021-06-01",) * 2),
        ("15 March 2024", ("2024-03-15",) * 2),
        ("the second quarter of 2018", ("2018-04", "2018-06")),
        ("first half of 2020", ("2020-01", "2020-06")),
        ("second half of 2019", ("2019-07", "2019-12")),
        ("2018 to date", ("2018", "2025-06-18")),
        ("2020 through today", ("2020", "2025-06-18")),
    ],
)
def test_english_civil_period_is_one_condition(query, bounds):
    assert read(f"Rainfall in {query}") == [("time", query, bounds, "")]


@pytest.mark.parametrize(
    "query", ["2020 to date of birth", "2020 TO DATE OF death"]
)
def test_to_date_of_keeps_the_subject_and_single_year(query):
    (period,) = read_mentions(query, CLOCK)
    assert period.values == ("2020", "2020")
    assert own_words(query, (period,)) == query[5:]


@pytest.mark.parametrize("query", ["Only 2016", "Just 2020 please"])
def test_only_a_year_rules_out_excluding_it(query):
    (period,) = read_mentions(query, CLOCK)
    assert period.alone
    assert "exclude" not in allowed_roles(period, SearchState())
    (other,) = read_mentions(query + ", cancel it", CLOCK)
    assert "exclude" in allowed_roles(other, SearchState())


@pytest.mark.parametrize(
    "query",
    [
        "Air quality near Taipei in 2021",
        "Air quality near Taipei in 2021 for schools",
        "Rainfall around Taipei City in CSV",
        "Tides nearest to Taipei in PDF",
    ],
)
def test_near_ends_at_the_place_before_another_filter(query):
    place, other = read_mentions(query, CLOCK)
    assert place.values == ("county:63000",)
    assert place.cue == "nearby"
    assert other.field in {"time", "formats"}


@pytest.mark.parametrize(
    "query",
    [
        "Tides near Taipei Station",
        "Air quality near Taipei in Japan",
        "rainfall near Taipei in the United States",
        "rainfall near Taipei in the Netherlands",
        "rainfall near Taipei in an unnamed country",
        "rainfall near Taipei in the mountains",
    ],
)
def test_near_cannot_shorten_a_different_anchor_to_the_city(query):
    assert all(item.cue != "nearby" for item in read_mentions(query, CLOCK))


@pytest.mark.parametrize("query", ["Newest road data", "Tides, newest first"])
def test_newest_requests_the_same_order_as_latest(query):
    [(field, text, values, cue)] = read(query)
    assert (field, text.lower(), values, cue) == (
        "other",
        "newest",
        (),
        "latest",
    )


def test_phrases_read_together_as_they_read_alone():
    phrases = (
        "1990年代",
        "五年內",
        "去年",
        "2009到2004",
        "結束年是2012",
        "SPSS 檔",
        "桃竹苗",
        "取消格式限制",
        "最新",
    )
    for first, second in permutations(phrases, 2):
        together = [item[:3] for item in read(f"{first}，{second}")]
        alone = [item[:3] for item in read(first) + read(second)]
        assert together == alone


@pytest.mark.parametrize(
    ("query", "count"),
    [
        ("2004年底到2007年中到2009年初的蛙類", 1),
        ("民國九十九年內，去年的10月", 2),
        ("hives last year in October, October of last year", 2),
        ("2009年10月至今，五年內", 2),
        ("全台南部地區，台南市的 Excel 試算表", 4),
        ("2004到2009，2010-15，2012年第二季到第三季", 4),
        ("不要 PDF，取消所有條件，不限年份", 3),
    ],
)
def test_two_mentions_never_own_the_same_characters(query, count):
    mentions = read_mentions(query, CLOCK)
    assert len(mentions) == count
    end = 0
    for mention in mentions:
        start, stop = mention.span
        assert end <= start < stop
        assert query[start:stop] == mention.text
        end = stop


def test_relative_periods_have_no_value_without_a_clock():
    assert read("去年的蜂箱", None) == [("time", "去年", (), "")]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("蛾類 KML", [("formats", "KML", ("KML",), "")]),
        ("moths, no KML", [("formats", "KML", ("KML",), "exclude")]),
        ("移除 KML 限制", [("formats", "KML", ("KML",), "remove")]),
        (
            "同時有 KML 和 CSV",
            [
                ("formats", "KML", ("KML",), "together"),
                ("formats", "CSV", ("CSV",), "together"),
            ],
        ),
        (
            ".gpx 和 .kmz 都要",
            [
                ("extensions", ".gpx", ("gpx",), "together"),
                ("extensions", ".kmz", ("kmz",), "together"),
            ],
        ),
        # The negation belongs to the format, not to the period before it.
        (
            "近兩年 KML 不要",
            [
                ("time", "近兩年", ("2023-06-18", "2025-06-18"), ""),
                ("formats", "KML", ("KML",), "exclude"),
            ],
        ),
        # Each period belongs to one format, which one state cannot say.
        (
            "2011 的 KML 或 2016 的 CSV",
            [
                ("time", "2011", (), "unclear_bound"),
                ("formats", "KML", (), ""),
                ("time", "2016", (), "unclear_bound"),
                ("formats", "CSV", (), ""),
            ],
        ),
        # One search can hold both formats, but not one period for each.
        (
            "the 2016 CSV and the 2017 XLSX",
            [
                ("time", "2016", (), "unclear_bound"),
                ("formats", "CSV", ("CSV",), ""),
                ("time", "2017", (), "unclear_bound"),
                ("formats", "XLSX", ("XLSX",), ""),
            ],
        ),
        # A lower and an upper bound are one period for both formats.
        (
            "since 2016 as CSV and KML until 2019",
            [
                ("time", "2016", ("2016", "2016"), "from"),
                ("formats", "CSV", ("CSV",), ""),
                ("formats", "KML", ("KML",), ""),
                ("time", "2019", ("2019", "2019"), "until"),
            ],
        ),
        (
            "2016 年以後的 CSV 和 2019 年以前的 KML",
            [
                ("time", "2016 年", ("2016", "2016"), "from"),
                ("formats", "CSV", ("CSV",), ""),
                ("time", "2019 年", ("2019", "2019"), "until"),
                ("formats", "KML", ("KML",), ""),
            ],
        ),
        # These years and formats combine freely.
        (
            "2016 年或 2017 年的 KML 或 CSV",
            [
                ("time", "2016 年", ("2016", "2016"), "unclear_bound"),
                ("time", "2017 年", ("2017", "2017"), "unclear_bound"),
                ("formats", "KML", ("KML",), ""),
                ("formats", "CSV", ("CSV",), ""),
            ],
        ),
    ],
)
def test_reads_file_values_and_their_wording(query, expected):
    assert read(query) == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("宜蘭的溫泉", [("宜蘭", (f"county:{YILAN}",), "")]),
        ("只看宜蘭的溫泉", [("宜蘭", (f"county:{YILAN}",), "only")]),
        ("Hualien hot springs", [("Hualien", (f"county:{HUALIEN}",), "")]),
        ("宜蘭以外的溫泉", [("宜蘭", (f"county:{YILAN}",), "exclude")]),
        ("南部的溫泉", [("南部", ("region:南部",), "")]),
        (
            "嘉義的溫泉",
            [
                (
                    "嘉義",
                    (f"county:{CHIAYI_COUNTY}", f"county:{CHIAYI_CITY}"),
                    "",
                )
            ],
        ),
        ("韓國溫泉", [("韓國", (), "")]),
        ("中台灣的溫泉", [("中台灣", ("region:中部",), "")]),
        # Several counties that match no catalog region.
        ("桃竹苗的溫泉", [("桃竹苗", (), "")]),
        ("大台北地區的溫泉", [("大台北地區", (), "")]),
        ("mid Taiwan hot springs", [("mid Taiwan", (), "")]),
        ("高屏溪", []),
        ("取消宜蘭限制", [("宜蘭", (f"county:{YILAN}",), "remove")]),
        ("不要拿掉花蓮", [("花蓮", (f"county:{HUALIEN}",), "keep")]),
        (
            "新竹附近的道路",
            [("新竹", ("county:10004", "county:10018"), "nearby")],
        ),
        ("那附近的溫泉", [("附近", (), "nearby")]),
        ("宜蘭附近的溫泉", [("宜蘭", (f"county:{YILAN}",), "nearby")]),
        ("springs near Yilan", [("Yilan", (f"county:{YILAN}",), "nearby")]),
        (
            "宜蘭 3 公里內的溫泉",
            [("宜蘭", (f"county:{YILAN}",), ""), ("3 公里內", (), "")],
        ),
        (
            "座標 24.7,121.7 半徑 3 公里的溫泉",
            [
                (
                    "座標 24.7,121.7 半徑 3 公里",
                    ("radius:121.7000000,24.7000000,3.000000",),
                    "",
                )
            ],
        ),
    ],
)
def test_reads_places_with_every_possible_area(query, expected):
    assert read(query) == [("place", *item) for item in expected]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("不限時間", [("time", "不限時間")]),
        ("不限時間的溫泉", [("time", "不限時間")]),
        ("any year is fine", [("time", "any year is fine")]),
        ("溫泉 不限格式", [("formats", "不限格式")]),
        ("any format will do", [("formats", "any format will do")]),
        ("不限副檔名", [("extensions", "不限副檔名")]),
        ("不管哪一年", [("time", "不管哪一年")]),
        ("regardless of format", [("formats", "regardless of format")]),
        ("範圍不限", [("place", "範圍不限")]),
        ("不限地區", [("place", "不限地區")]),
        (
            "不限時間和格式",
            [("formats", "不限時間和格式"), ("time", "不限時間和格式")],
        ),
        (
            "時間、地點都不限",
            [("place", "時間、地點都不限"), ("time", "時間、地點都不限")],
        ),
        ("frogs with no date limit", [("time", "no date limit")]),
        (
            "clear the format restriction",
            [("formats", "clear the format restriction")],
        ),
        ("anywhere is fine", [("place", "anywhere is fine")]),
        ("改成全台", [("place", "全台")]),
        ("全台的蛙類", [("place", "全台")]),
        ("nationwide frog counts", [("place", "nationwide")]),
        ("取消地區限制", [("place", "取消地區限制")]),
        ("什麼時候都可以", [("time", "什麼時候都可以")]),
        ("show all formats", [("formats", "all formats")]),
        (
            "show all formats and all years",
            [("formats", "all formats"), ("time", "all years")],
        ),
        (
            "no format limit and no date limit",
            [("formats", "no format limit"), ("time", "no date limit")],
        ),
        (
            "不限年份和不限格式",
            [("time", "不限年份"), ("formats", "不限格式")],
        ),
        ("rivers from all years", [("time", "all years")]),
        ("顯示所有格式", [("formats", "所有格式")]),
        ("都不限", [("all", "都不限")]),
        ("取消所有條件", [("all", "取消所有條件")]),
        ("clear all filters", [("all", "clear all filters")]),
        ("clear all date filters", [("time", "clear all date filters")]),
        (
            "clear the publisher filter",
            [("publisher", "clear the publisher filter")],
        ),
        ("any data type is fine", [("data_type", "any data type is fine")]),
        ("不限資料類型", [("data_type", "不限資料類型")]),
        # These name a subject.
        ("any time series data", []),
        ("資料類型轉換", []),
        ("book publishers", []),
        ("《不限時間》", []),
        # The reply does not say which limit it lifts.
        ("隨便", []),
    ],
)
def test_reads_closed_phrases_that_lift_a_limit(query, expected):
    assert read(query) == [(*item, (), "any") for item in expected]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("全台東部的溫泉", [("全台", "any"), ("東部", "")]),
        ("全台中部地區的溫泉", [("全台", "any"), ("中部地區", "")]),
        ("全台灣的北部地區", [("台灣的北部地區", "")]),
        ("全台東的溫泉", [("台東", "")]),
        ("不限地區，北部", [("不限地區", "any"), ("北部", "")]),
        ("北部地區都可以", [("北部地區", "")]),
        ("宜蘭縣市都行", [("宜蘭縣", "")]),
        ("東部任何地區都可以", [("東部", "")]),
        ("任何東部地區的溫泉", [("東部地區", "")]),
        (
            "any region in northern Taiwan",
            [("any region", "any"), ("northern Taiwan", "")],
        ),
        # The wording may keep the region or lift it.
        ("北部地區不限", [("北部地區", ""), ("不限", "any")]),
        ("北部都不限", [("北部", ""), ("都不限", "any")]),
        (
            "Yilan area doesn't matter",
            [("Yilan", ""), ("doesn't matter", "any")],
        ),
    ],
)
def test_lifting_the_place_limit_keeps_a_named_region(query, expected):
    read_as = read(query)
    assert [(text, cue) for _, text, _, cue in read_as] == expected
    assert {field for field, *_ in read_as} == {"place"}


@pytest.mark.parametrize(
    ("query", "place", "field", "waiver"),
    [
        ("中部地區任何年份都可以", "中部地區", "time", "任何年份都可以"),
        ("東部地區不限年份", "東部地區", "time", "不限年份"),
        ("宜蘭地區不限格式", "宜蘭", "formats", "不限格式"),
        (
            "東部地區的溫泉，什麼格式都行",
            "東部地區",
            "formats",
            "什麼格式都行",
        ),
        ("任何格式都可以，南部地區", "南部地區", "formats", "任何格式都可以"),
        (
            "northern region, any format is fine",
            "northern region",
            "formats",
            "any format is fine",
        ),
        (
            "southern region reservoirs any year is fine",
            "southern region",
            "time",
            "any year is fine",
        ),
        (
            "any file type is ok in eastern Taiwan",
            "eastern Taiwan",
            "formats",
            "any file type is ok",
        ),
    ],
)
def test_any_lifts_only_the_limit_that_it_is_written_about(
    query, place, field, waiver
):
    read_as = {text: (found, cue) for found, text, _, cue in read(query)}
    assert read_as == {place: ("place", ""), waiver: (field, "any")}


@pytest.mark.parametrize("unit", ["2018 ", "2018到", "去年、", "近三年 "])
def test_a_message_full_of_dates_is_read_once(monkeypatch, unit):
    parsed = {}

    def count(name):
        original = getattr(time_cues, name)
        sizes = parsed[name] = []

        def counted(*args):
            sizes.append(len(args[0]))
            return original(*args)

        monkeypatch.setattr(time_cues, name, counted)

    count("stated_range_parts")
    count("_excluded_date")
    query = (unit * MAX_QUERY_CHARS)[:MAX_QUERY_CHARS].strip()
    mentions = read_mentions(query, CLOCK)
    # Every date is numbered or named, and only a few are examined.
    assert "".join(m.text for m in mentions).count(unit[0]) > 50
    assert sum(parsed["stated_range_parts"]) <= 3 * MAX_QUERY_CHARS
    assert len(parsed["_excluded_date"]) <= MAX_MENTIONS
    assert not any(m.values for m in mentions[MAX_MENTIONS:])


def test_repeated_condition_has_one_number_for_each_place():
    assert read("《2006年植被圖》，2006年的") == [
        ("time", "2006年", ("2006", "2006"), "topic"),
        ("time", "2006年", ("2006", "2006"), ""),
    ]
    assert read("KML 地圖，不要 KML") == [
        ("formats", "KML", ("KML",), ""),
        ("formats", "KML", ("KML",), "exclude"),
    ]


def test_numbers_follow_the_written_order():
    query = "宜蘭 2015年以後的溫泉，要 CSV，不限地區"
    assert [mention.text for mention in read_mentions(query, CLOCK)] == [
        "宜蘭",
        "2015年",
        "CSV",
        "不限地區",
    ]


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("雨量，台中不需要、嘉義縣需要", ["exclude", ""]),
        ("雨量，台中不要，花蓮要", ["exclude", ""]),
        ("雨量，花蓮要、台中不要", ["", "exclude"]),
        ("花蓮和台中不需要，台南需要", ["exclude", "exclude", ""]),
        ("不要台中、花蓮", ["exclude", "exclude"]),
        ("台北市、台北市都不要", ["exclude"]),
        ("台中、花蓮、台中都不要", ["exclude", "exclude"]),
        ("rainfall in Hualien, not Taichung", ["", "exclude"]),
        ("rainfall, Taichung not needed, Tainan needed", ["exclude", ""]),
        ("rainfall for Tainan but not Taichung", ["", "exclude"]),
    ],
)
def test_a_refusal_covers_only_the_places_beside_it(query, cues):
    places = [item for item in read_mentions(query) if item.field == "place"]
    assert [item.cue for item in places] == cues


@pytest.mark.parametrize(
    ("query", "values"),
    [
        ("雨量前年11月至今年2月", ("2023-11", "2025-02")),
        ("去年6月到今年3月的雨量", ("2024-06", "2025-03")),
        ("2020年迄今的雨量", ("2020", "2025-06-18")),
        ("2020年12月至今日的雨量", ("2020-12", "2025-06-18")),
    ],
)
def test_the_present_ends_a_period_only_where_no_date_follows(query, values):
    clock = {
        "reference_time": "2025-06-18T01:00:00Z",
        "timezone": "Asia/Taipei",
    }
    (mention,) = read_mentions(query, clock)
    assert mention.values == values


@pytest.mark.parametrize(
    "query",
    [
        "rainfall after December 2020 and before February 2021",
        "after 2018 and before 2021",
        "since March 2018 and before May 2021",
        "自2018年之後且在2021年之前",
    ],
)
def test_two_open_bounds_name_the_two_ends(query):
    mentions = read_mentions(query)
    assert [mention.cue for mention in mentions] == ["from", "until"]


def test_a_bound_after_the_date_still_reads():
    assert [m.cue for m in read_mentions("2015 and before in CSV")][0] == (
        "until"
    )


@pytest.mark.parametrize(
    "query",
    [
        "找砂洲分布，2022 筆資料",
        "找砂洲分布，2022筆資料",
        "Show sandbar distribution, 2022 records",
        "2021 個測站的雨量",
        "2020 公尺以上的山",
        "2024號測站的雨量",
        "2010 號公車的班次",
        "編號 2015 的水井",
        "station no. 2019 rainfall",
        "record #2020",
        "1200 位受訪者的問卷",
        "1080 筆資料",
        "1624 座橋",
        "1624座橋樑",
        "1650 棵行道樹",
        "1700 戶人家",
        "1726條土石流潛勢溪流",
        "1750號測站的雨量",
        "1874 個人參加",
        "1874 家醫院",
        "1850 名學生",
        "1870 張地圖",
        "1899 種植物",
        "1700 餘冊古籍",
        "1624 records of owls",
        "station no. 1661 rainfall",
        "locations of 1650 street trees",
        "noise levels at 1688 convenience stores",
        "interviews with 1645 organic rice farmers",
        "a survey of 1800 fishermen",
        "at least 1624 bridges",
        "不到 1650 戶",
        "2016 座橋",
        "2016 棟大樓",
    ],
)
def test_a_count_or_a_number_of_a_thing_is_no_year(query):
    # The planner gets no number for it, so no answer can make it a year.
    assert read_mentions(query) == ()


@pytest.mark.parametrize(
    "query",
    [
        "1624台灣地圖",
        "1661 人物誌",
        "1684 名勝",
        "1870 種植面積",
        "1870 家書",
        "1870 名畫",
        "1874 口述歷史",
        "1874 處分書",
        "1895 條約",
        "1895 本島人",
        "2016 家暴統計",
        "2016 座談會",
        "2016 戶籍人口",
        "2016 位置圖",
        "2016 頁岩分布",
        "2016 坪林地圖",
        "2016 棟數統計",
        "2016 冊頁",
    ],
)
def test_a_subject_that_starts_like_a_count_keeps_the_year(query):
    ((field, text, values, _),) = [
        item for item in read(query) if item[0] == "time"
    ]
    assert (field, text, values) == ("time", query[:4], (query[:4],) * 2)


@pytest.mark.parametrize(
    ("query", "values"),
    [
        ("1895 photographs", ("1895", "1895")),
        ("a map of 1895 Taiwan", ("1895", "1895")),
        ("a map of 1661 with forts", ("1661", "1661")),
        ("maps of 1895 across counties", ("1895", "1895")),
        ("a map of 1874 showing villages", ("1874", "1874")),
        ("trade with 1860s treaty ports", ("1860", "1869")),
        ("harbours of 1874 to 1895", ("1874", "1895")),
        ("maps of 1874 depicting ports", ("1874", "1874")),
        ("results of the year of 1874 surveys", ("1874", "1874")),
        ("the crops of 1874 harvest status", ("1874", "1874")),
    ],
)
def test_an_english_year_before_a_noun_is_no_count(query, values):
    assert [item[2] for item in read(query) if item[0] == "time"] == [values]


@pytest.mark.parametrize(
    "query",
    [
        "1895-1899 家計調查",
        "1700-1885 本草綱目",
        "1600-1650 戶人家",
        "2010-2015 本市雨量",
        "2010-2015 口罩地圖",
        "2010-2015 座椅",
    ],
)
def test_a_subject_that_starts_like_a_count_keeps_the_range(query):
    ((_, text, values, _),) = read(query)
    assert (text, values) == (query[:9], (query[:4], query[5:9]))


@pytest.mark.parametrize(
    ("query", "cue"),
    [
        ("maps as of 1874 depicting ports", "until"),
        ("maps as of 1874 villages", "until"),
        ("截至 1874 名學生", "until"),
        ("早於 1874 戶籍制度", "until"),
        ("早於 1874 位學生", "until"),
        ("西元 1874 名學生", ""),
    ],
)
def test_a_date_cue_wins_over_a_count_before_1900(query, cue):
    ((field, text, values, found),) = read(query)
    assert (field, text[-4:], values) == ("time", "1874", ("1874", "1874"))
    assert found == cue


@pytest.mark.parametrize(
    ("simplified", "traditional"),
    [
        ("云林县", "雲林縣"),
        ("嘉义县", "嘉義縣"),
        ("台东县", "臺東縣"),
        ("屏东县", "屏東縣"),
        ("宜兰县", "宜蘭縣"),
        ("花莲县", "花蓮縣"),
        ("桃园市", "桃園市"),
        ("金门县", "金門縣"),
        ("连江县", "連江縣"),
        ("彰化县", "彰化縣"),
        ("宜兰", "宜蘭"),
        ("屏东", "屏東"),
        ("桃园", "桃園"),
    ],
)
def test_a_county_reads_alike_in_both_scripts(simplified, traditional):
    for query in (
        "{}的溫泉",
        "{}附近的溫泉",
        "離{}最近的測站",
        "只限{}的雨量",
        "不要{}的雨量",
        "{}和高雄市的地震",
        "{}溪流域水質",
        "{}結義的繪本",
        "找「{}志」",
    ):
        one = read_mentions(query.format(simplified))
        other = read_mentions(query.format(traditional))
        assert [replace(item, text="") for item in one] == [
            replace(item, text="") for item in other
        ]
        assert [item.text for item in one] == [
            item.text.replace(traditional, simplified) for item in other
        ]
    assert read_mentions(f"{simplified}的溫泉")[0].values


@pytest.mark.parametrize("name", ["台东县", "臺東縣"])
def test_the_nearest_place_leaves_the_topic_in_both_scripts(name):
    query = f"離{name}最近的測站"
    (mention,) = read_mentions(query)
    applied = apply_roles(
        SearchState(), (mention,), {"1": "near"}, query, "new_search"
    )
    assert applied.state == SearchState(topic="測站", place=f"near:{TAITUNG}")


@pytest.mark.parametrize(
    "query",
    [
        "published by Bay Lab, or East Lab",
        "published by East Lab, or Bay Lab",
        "not by Bay Lab or East Lab",
        "not by East Lab or Bay Lab",
        "published by Bay Lab or published by East Lab",
        "找臺南市政府發布的資料或臺北市政府發布的資料",
        "找臺北市政府發布的資料或臺南市政府發布的資料",
        "不要臺北市政府發布或臺南市政府提供的資料",
        "找臺南市政府或臺北市政府發布的資料",
        "找臺南市政府、臺北市政府發布的資料",
    ],
)
def test_publisher_alternatives_leave_one_notice(query):
    labels = ["Bay Lab", "East Lab", "臺南市政府", "臺北市政府"]
    found = read_mentions(query, publisher_labels=labels)
    (item,) = found
    assert item.field == "other"
    assert item.text == query.removeprefix("找")
    result = apply_roles(
        SearchState(), found, {"1": "include"}, "潮位", "new_search"
    )
    assert result.state.publisher is None
    assert len(result.notices) == 1


def test_two_verbs_share_one_publisher():
    query = "農業部發布或提供的資料"
    (item,) = read_mentions(query, publisher_labels=["農業部"])
    assert item.values == ("農業部",)
    assert item.text == "農業部發布或提供"


@pytest.mark.parametrize(
    ("query", "phrase", "label", "before"),
    [
        ("台南 農業部發布的水質", "農業部發布", "農業部", "place"),
        ("CSV 農業部發布", "農業部發布", "農業部", "formats"),
        ("找 ODC 發布的資料", "ODC 發布", "Ocean Data Center (ODC)", ""),
        ("由 NTU 提供的資料", "由 NTU 提供", "國立臺灣大學 (NTU)", ""),
        ("台南水質 農業部提供", "農業部提供", "農業部", "place"),
        (
            "找 Ocean Data Center 發布",
            "Ocean Data Center 發布",
            "Ocean Data Center (ODC)",
            "",
        ),
    ],
)
def test_spaces_before_chinese_verbs(query, phrase, label, before):
    found = read_mentions(query, publisher_labels=[label])
    assert [m.field for m in found[:-1]] == ([before] if before else [])
    assert found[-1].text == phrase
    assert found[-1].values == (label,)
    assert query[slice(*found[-1].span)] == phrase


@pytest.mark.parametrize("query", ["由臺北發布的資料", "published by Taipei"])
def test_explicit_publisher_place_is_not_a_location(query):
    (item,) = read_mentions(query)
    assert item.field == "other"
    assert not item.values


def test_spaced_names_still_share_one_notice():
    query = "找 ODC 或 NTU 發布的資料"
    (item,) = read_mentions(query, publisher_labels=["ODC", "NTU"])
    assert item.field == "other"


def test_explicit_publisher_after_a_place_keeps_only_the_first_place():
    found = read_mentions("台南 由臺北發布的資料")
    assert [(item.field, item.text) for item in found] == [
        ("place", "台南"),
        ("other", "由臺北發布"),
    ]


def test_subject_between_publishing_verbs_does_not_select_the_first():
    query = "找農業部發布的水質或臺北市政府發布的水質"
    found = read_mentions(query, publisher_labels=["農業部", "臺北市政府"])
    (item,) = found
    assert item.field == "other"
    assert "臺北市政府" in item.text


def test_a_run_of_limits_includes_every_name():
    limits = "日期" * 60 + "不限"
    (((start, end), field),) = lifted_fields(limits)
    assert (end, field) == (len(limits), "time")
    assert start == 0


def test_a_long_run_of_pointing_words_finishes():
    """Reading the whole run again from each word would take minutes."""
    assert not list(periods("那" * 50_000))
    assert next(periods("過去的這三年"))[0] == "過去的這三年"
    assert next(periods("那" * 9 + "年"))[0] == "那" * 9 + "年"
    (period,) = read_mentions("上" * 9 + "年", CLOCK)
    assert period.span == (0, 10)


def test_a_long_quotation_counts_as_one_space_in_a_run():
    period = read(f"改查水獺，年份「{'水' * 40}」照舊")
    assert [(item[0], item[3]) for item in period] == [("time", "keep")]


def test_each_publishing_verb_looks_up_its_words_once():
    class Names(dict):
        lookups = 0

        def __contains__(self, name):
            Names.lookups += 1
            return super().__contains__(name)

        def get(self, name, default=None):
            Names.lookups += 1
            return super().get(name, default)

    names = Names({"中央氣象署": ("中央氣象署",)})
    query = "想要 發布 " * 80
    assert all(
        item.field != "publisher"
        for item in read_mentions(query, publisher_names=names)
    )
    assert 0 < Names.lookups <= 80 * len(query)


def test_a_repeated_period_is_read_once_in_a_turn(monkeypatch):
    phrases = []

    def counted(text):
        phrases.append(text)
        return fiscal_year_offset(text)

    monkeypatch.setattr(time, "fiscal_year_offset", counted)
    mentions = read_mentions("今天、去年、" * 40, CLOCK)
    assert {item.field for item in mentions} == {"time"}
    assert sorted(phrases) == ["今天", "去年"]


def test_the_spaces_of_a_long_quotation_are_read_once():
    # Splitting the spaces in every way needs minutes for these inputs.
    spaces = " " * 4_000
    assert file_polarity("", f"{spaces}x") is None
    assert file_polarity("", f"{spaces}不需要") == "exclude"
    assert _near_place(f"around{spaces}，水質") is None
    assert _near_place(f"around{spaces}Taipei for rain") == "Taipei"
    assert without_quantities(f"資料量{spaces}水 3 筆") == (
        f"資料量{spaces}水    "
    )
    spaces = " " * 30_000
    assert not stated_years(f"10月{spaces}水")
    assert not [*lifted_fields(f"任何{spaces}水")]
    assert [*lifted_fields(f"任何{spaces}條件")]


def test_unread_items_look_at_each_found_span_once():
    class Item:
        reads = 0

        @property
        def span(self):
            Item.reads += 1
            return 0, 2

    items = [Found((at, at + 2), "time") for at in range(1, 41)]
    assert unread(items, [Item()] * 5) == items[1::2]
    assert Item.reads == 5


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("拿掉花蓮", "但保留 GeoJSON"),
        ("取消 2019 年", "但留著臺南"),
        ("更新日期不限", "但要 2021 年的"),
        ("不是 SHP", "但不要 CC BY"),
        ("SHP 不要", "但是 ODS 可以"),
        ("取消高雄", "但格式照舊"),
        ("取消臺北", "但林務署發布的"),
        ("林務署發布的", "但取消臺北"),
        ("不要 2019 年", "但臺北也可以"),
        ("不要 ZIP", " 但其他格式都行"),
        ("remove Hualien", " but keep GeoJSON"),
        ("clear 2018", " but add .zip"),
        ("only SHP files", " but no KML"),
    ],
)
def test_but_ends_a_clause_as_a_comma_does(first, second):
    def cues(query):
        return [(field, *rest) for field, _, *rest in read(query)]

    assert cues(first + second) == cues(f"{first},{second}")


@pytest.mark.parametrize(
    ("query", "cue"),
    [
        ("2019 年不但有水質，還有雨量", ""),
        ("ODS 非但沒有，SHP 也沒有", "unclear_refusal"),
        ("拿掉花蓮的但丁特展", ""),
        ("取消 2019 年的但澤港照片", ""),
        ("取消臺南但馬牛肉展", ""),
        ("drop the Hualien butterfly count", "exclude"),
        ("remove 2019 all-but-one tests", "exclude"),
    ],
)
def test_a_longer_word_with_but_in_it_is_not_cut(query, cue):
    assert read(query)[0][-1] == cue


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("臺北不但有 PDF，還有 CSV", ["", "", "added"]),
        ("還有 CSV，臺北不但有 PDF", ["added", "", ""]),
    ],
)
def test_not_only_refuses_nothing(query, cues):
    assert [cue for *_, cue in read(query)] == cues
    before, after = with_breaks(query).split("PDF")
    assert not nearby_refusal(before, after, is_last=True)


@pytest.mark.parametrize(
    ("query", "names"),
    [
        ("不要但丁也不要莫內", ["但丁", "莫內"]),
        ("不要莫內也不要但丁", ["莫內", "但丁"]),
        ("海龜，不要照片但不要莫內", ["照片", "莫內"]),
        ("exclude photos but exclude maps", ["photos", "maps"]),
    ],
)
def test_each_of_two_refused_subjects_counts(query, names):
    found = [query[slice(*span)] for span, _ in subject_refusals(query)]
    assert [name.strip() for name in found] == names


def test_a_quoted_title_beside_a_refused_place_ends_nothing():
    assert read("不要「愛但不說」臺北的")[-1][-1] == "exclude"


def test_a_refused_name_with_but_in_it_stays_refused():
    assert read("不要但丁 2019 年的展覽") == read("不要莫內 2019 年的展覽")


@pytest.mark.parametrize(
    "query",
    [
        "no files but KML",
        "I don't want anything but the KML files",
        "drop all but KML",
    ],
)
def test_all_but_a_file_asks_for_that_file(query):
    [(_, _, _, cue)] = read(query)
    assert cue == "refused_twice"


def test_an_english_publisher_ends_before_but():
    query = "published by Water Bureau but keep Taipei"
    found = read_mentions(query, publisher_labels=["Water Bureau"])
    assert [(item.field, item.cue) for item in found] == [
        ("publisher", ""),
        ("place", "keep"),
    ]


def test_two_extensions_before_but_belong_together():
    assert [cue for *_, cue in read("only .csv and .pdf but not .zip")] == [
        "together",
        "together",
        "exclude",
    ]


def test_a_publisher_after_but_is_noticed_without_a_comma():
    found = read("拿掉 2019 年但只要林務署發布的")
    assert [(field, text) for field, text, *_ in found] == [
        ("time", "2019 年"),
        ("other", "只要林務署發布"),
    ]
