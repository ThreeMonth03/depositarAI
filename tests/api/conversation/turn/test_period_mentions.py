"""Read periods with the words and offsets of the original message."""

import pytest

from depositarai.api.conversation.dates import time
from depositarai.api.conversation.dates.calendar_eras import fiscal_year_offset
from depositarai.api.conversation.turn import time_cues
from depositarai.api.conversation.turn.mention_parts import MAX_MENTIONS
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.period_mentions import periods
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.turn.topic_text import own_words
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.query import MAX_QUERY_CHARS
from tests.api.conversation.fixtures.mentions import CLOCK, read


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
        ("2020年第1季到2021年第2季", ("2020-01", "2021-06")),
        ("2019年到2020年Q1", ("2019", "2020-03")),
        ("去年到今年第一季", ("2024", "2025-03")),
        ("2020年第一季到2021年", ("2020-01", "2021")),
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
LAST_WEEK = ("2025-06-09", "2025-06-15")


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
        ("上週|上周|前一週|前1周|last week", LAST_WEEK),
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
            "去年至今|去年度到現在|last year to now|last year to the present",
            ("2024-01-01", "2025-06-18"),
        ),
        (
            "前年至今|two years ago through present",
            ("2023-01-01", "2025-06-18"),
        ),
        ("上個月到現在|last month to now", ("2025-05-01", "2025-06-18")),
        ("上週到目前|last week until now", ("2025-06-09", "2025-06-18")),
        ("近三年至今", ("2022-06-18", "2025-06-18")),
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
        ("3月到第三季", "3月到第三季", ("2016-03", "2016-09")),
        ("雨量12月到2月", "12月到2月", ("2016-12", "2017-02")),
        ("12到2月", "12到2月", ("2016-12", "2017-02")),
        ("12月25日到1月5日", "12月25日到1月5日", ("2016-12-25", "2017-01-05")),
        (
            "rain December to February",
            "December to February",
            ("2016-12", "2017-02"),
        ),
        (
            "January to March to May",
            "January to March to May",
            ("2016-01", "2016-05"),
        ),
        ("only March", "March", ("2016-03", "2016-03")),
        ("May to July", "May to July", ("2016-05", "2016-07")),
        ("2020年3月", "2020年3月", ("2020-03", "2020-03")),
        ("去年3月", "去年3月", ("2024-03", "2024-03")),
    ],
)
def test_a_part_of_a_year_takes_the_year_in_force(query, text, values):
    (mention,) = read_mentions(query, CLOCK, "2016")
    assert (mention.text, mention.values) == (text, values)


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


@pytest.mark.parametrize("period", ["2024年1月至3月", "2024年1至3月"])
@pytest.mark.parametrize("separator", ["，", ", ", "、"])
def test_a_shared_end_month_leaves_the_next_year_free(period, separator):
    items = read(f"{period}{separator}2025年也要")
    assert [item[1:3] for item in items] == [
        (period, ("2024-01", "2024-03")),
        ("2025年", ("2025", "2025")),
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


@pytest.mark.parametrize(
    ("query", "bounds"),
    [
        ("March 15, 2024", ("2024-03-15",) * 2),
        ("June 1 2021", ("2021-06-01",) * 2),
        ("15 March 2024", ("2024-03-15",) * 2),
        ("the second quarter of 2018", ("2018-04", "2018-06")),
        ("Q2 2020", ("2020-04", "2020-06")),
        ("Q4 of 2019", ("2019-10", "2019-12")),
        ("Q2 to Q4 of 2020", ("2020-04", "2020-12")),
        ("Q1-Q3 2021", ("2021-01", "2021-09")),
        ("Q3 2019 to Q1 2020", ("2019-07", "2020-03")),
        ("2019 Q1 to Q3 2020", ("2019-01", "2020-09")),
        ("Q2 2020 to now", ("2020-04", "2025-06-18")),
        ("first half of 2020", ("2020-01", "2020-06")),
        ("second half of 2019", ("2019-07", "2019-12")),
        ("2018 to date", ("2018", "2025-06-18")),
        ("2020 through today", ("2020", "2025-06-18")),
    ],
)
def test_english_civil_period_is_one_condition(query, bounds):
    assert read(f"Rainfall in {query}") == [("time", query, bounds, "")]


@pytest.mark.parametrize(
    ("query", "bounds"),
    [
        ("Q2 2020", ("2020-04", "2020-06")),
        ("去年到現在", ("2024-01-01", "2025-06-18")),
        ("last year to now", ("2024-01-01", "2025-06-18")),
    ],
)
def test_the_longest_message_keeps_a_period_at_its_end(query, bounds):
    message = query.rjust(MAX_QUERY_CHARS, "雨")
    assert read(message) == [("time", query, bounds, "")]


@pytest.mark.parametrize(
    ("query", "values"),
    [
        ("Q2 2020-05", [(), ("2020-05", "2020-05")]),
        ("Q2 2020–21", [(), ("2020", "2021")]),
        ("Q2 2020s", [(), ("2020", "2029")]),
        ("FAQ2 2020", [("2020", "2020")]),
        # The first one is in the year before, or can be.
        ("Q4 to Q1 2021", [(), ("2021-01", "2021-03")]),
        (
            "last year's Q1-Q2 2021",
            [("2024",) * 2, (), ("2021-04", "2021-06")],
        ),
        ("2019年的Q1到Q3 2020", [("2019-01", "2020-09")]),
        ("108年的Q1到Q3 2020", [("2019-01", "2020-09")]),
        # One end is open, so the last quarter alone has the year.
        ("Q1-Q3 2020 or earlier", [(), ("2020-07", "2020-09")]),
        ("Q1到Q3 2020以後", [(), ("2020-07", "2020-09")]),
        ("since Q1-Q3 2020", [(), ("2020-07", "2020-09")]),
        ("from Q1 to Q3 2020", [("2020-01", "2020-09")]),
    ],
)
def test_a_quarter_needs_a_whole_year_behind_it(query, values):
    assert [item[2] for item in read(query)] == values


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


def test_relative_periods_have_no_value_without_a_clock():
    assert read("去年的蜂箱", None) == [("time", "去年", (), "")]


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
    written_out = query.replace("去年", " 2024年")
    assert sum(parsed["stated_range_parts"]) <= 3 * len(written_out)
    assert len(parsed["_excluded_date"]) <= MAX_MENTIONS
    assert not any(m.values for m in mentions[MAX_MENTIONS:])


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


def test_a_repeated_period_is_read_once_in_a_turn(monkeypatch):
    phrases = []

    def counted(text):
        phrases.append(text)
        return fiscal_year_offset(text)

    monkeypatch.setattr(time, "fiscal_year_offset", counted)
    mentions = read_mentions("今天、去年、" * 40, CLOCK)
    assert {item.field for item in mentions} == {"time"}
    assert sorted(phrases) == ["今天", "去年"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("去年到現在的比較", ("去年", ("2024", "2024"), "unclear_bound")),
        ("last week until Friday", ("last week", LAST_WEEK, "unclear_bound")),
        ("last year on owls", ("last year", ("2024", "2024"), "")),
    ],
)
def test_other_words_after_a_relative_period_do_not_end_it_today(
    query, expected
):
    assert read(query) == [("time", *expected)]


def test_a_long_run_of_pointing_words_finishes():
    """Reading the whole run again from each word would take minutes."""
    assert not list(periods("那" * 50_000))
    assert next(periods("過去的這三年"))[0] == "過去的這三年"
    assert next(periods("那" * 9 + "年"))[0] == "那" * 9 + "年"
    (period,) = read_mentions("上" * 9 + "年", CLOCK)
    assert period.span == (0, 10)


@pytest.mark.parametrize(
    ("query", "values"),
    [
        ("雨量前年11月至今年2月", ("2023-11", "2025-02")),
        ("去年6月到今年3月的雨量", ("2024-06", "2025-03")),
        ("2020年迄今的雨量", ("2020", "2025-06-18")),
        ("2020年12月至今日的雨量", ("2020-12", "2025-06-18")),
        ("去年至今年2月的雨量", ("2024", "2025-02")),
        ("上個月至今天的雨量", ("2025-05", "2025-06-18")),
        ("自去年至今的雨量", ("2024-01-01", "2025-06-18")),
        ("從去年到現在為止的雨量", ("2024-01-01", "2025-06-18")),
        ("rain from last year on", ("2024-01-01", "2025-06-18")),
    ],
)
def test_the_present_ends_a_period_only_where_no_date_follows(query, values):
    clock = {
        "reference_time": "2025-06-18T01:00:00Z",
        "timezone": "Asia/Taipei",
    }
    (mention,) = read_mentions(query, clock)
    assert mention.values == values
