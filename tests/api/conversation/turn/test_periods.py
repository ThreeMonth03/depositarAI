"""Check the numbered phrase, the fallback and the committed period."""

import pytest

from depositarai.api.conversation.catalog_records import Resource
from depositarai.api.conversation.dates.calendar import calendar_text
from depositarai.api.conversation.dates.civil_dates import (
    stated_civil_periods,
    stated_date_literals,
)
from depositarai.api.conversation.execute.periods import _resource_interval
from depositarai.api.conversation.places.matching import read_area
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import (
    allowed_roles,
    plain_roles,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.conditions.predicates import date_bounds

CLOCK = {
    "reference_time": "2024-02-28T17:10:00Z",
    "timezone": "Asia/Taipei",
}


def check_period(query, phrase, values):
    mentions = read_mentions(query, CLOCK)
    (item,) = mentions
    assert (item.field, item.text, item.values) == ("time", phrase, values)
    state = SearchState()
    fallback = plain_roles(query, mentions, state)
    for roles in (fallback, {"1": "include"}):
        applied = apply_roles(state, mentions, roles, query, "new_search")
        time = applied.state.time
        if values:
            assert (time.start, time.end) == values
        else:
            assert time is None


@pytest.mark.parametrize(
    ("query", "phrase", "first", "last"),
    [
        ("2015年四季的水質", "2015年", "2015", "2015"),
        ("2015 年 四季水質", "2015 年", "2015", "2015"),
        ("2015年第四季水質", "2015年第四季", "2015-10", "2015-12"),
        ("2015年4季水質", "2015年4季", "2015-10", "2015-12"),
        ("2015 Q4 water", "2015 Q4", "2015-10", "2015-12"),
        ("2015年第二季度", "2015年第二季度", "2015-04", "2015-06"),
        ("2015年上半年", "2015年上半年", "2015-01", "2015-06"),
        ("2015年3到6月", "2015年3到6月", "2015-03", "2015-06"),
        ("2023年春季潮位", "2023年春季", "2023-03", "2023-05"),
        ("2023年夏天潮位", "2023年夏天", "2023-06", "2023-08"),
        ("2023年秋季潮位", "2023年秋季", "2023-09", "2023-11"),
        ("2023年冬季潮位", "2023年冬季", "2023-12", "2024-02"),
        ("民國112年的冬天", "民國112年的冬天", "2023-12", "2024-02"),
    ],
)
def test_civil_period(query, phrase, first, last):
    bounds = date_bounds(first)[0], date_bounds(last)[1]
    assert stated_civil_periods(query) == {bounds}
    (literal,) = stated_date_literals(query)
    span, period = literal
    assert query[slice(*span)] == phrase
    assert period == bounds
    check_period(query, phrase, (first, last))


@pytest.mark.parametrize(
    ("query", "first", "last"),
    [
        ("2021年4月到6月", "2021-04", "2021-06"),
        ("2021-04至6月", "2021-04", "2021-06"),
        ("2021/4至6月", "2021-04", "2021-06"),
        ("2020/1/1至3月31日", "2020-01-01", "2020-03-31"),
        ("2021年4月1日到6月3日", "2021-04-01", "2021-06-03"),
        ("2021年4月2日到6月", "2021-04-02", "2021-06"),
        ("2021年4月30日到4月30日", "2021-04-30", "2021-04-30"),
        ("2020年1月1日至2日", "2020-01-01", "2020-01-02"),
        ("2020/01/01至2日", "2020-01-01", "2020-01-02"),
        ("2020-01-01至2日", "2020-01-01", "2020-01-02"),
        ("2020-2-1至2日", "2020-02-01", "2020-02-02"),
        ("2020年1月1日～2日", "2020-01-01", "2020-01-02"),
        ("民國109年1月1日-31日", "2020-01-01", "2020-01-31"),
        ("2020年1月1號到2號", "2020-01-01", "2020-01-02"),
    ],
)
def test_shared_year_months_give_the_same_coverage_as_the_search(
    query, first, last
):
    check_period(query, query.replace("～", "~"), (first, last))
    check_file_period(query, first, last)


@pytest.mark.parametrize(
    ("query", "first", "last"),
    [
        ("2020年12月到2月", "2020-12", "2021-02"),
        ("2020年12到2月", "2020-12", "2021-02"),
        ("民國109年12月25日至1月5日", "2020-12-25", "2021-01-05"),
    ],
)
def test_an_earlier_month_without_a_year_is_in_the_next_one(
    query, first, last
):
    check_period(query, query, (first, last))
    check_file_period(query, first, last)


@pytest.mark.parametrize(
    "query", ["December 2020 to February", "December to February 2021"]
)
def test_an_english_winter_has_its_months_in_order(query):
    check_period(query, query, ("2020-12", "2021-02"))


def test_the_same_month_does_not_cross_a_year():
    query = "March to March 2021"
    check_period(query, query, ("2021-03", "2021-03"))
    assert calendar_text("March 2021").exact == "2021-03"
    with pytest.raises(ValueError):
        calendar_text("a" * 512 + " March 2021")


def test_a_thirteenth_month_cannot_start_a_range():
    assert stated_civil_periods("2020年13到2月") == {date_bounds("2020")[:2]}


@pytest.mark.parametrize(
    ("query", "first", "last"),
    [
        ("2020年下半年到2020年上半年", "2020-01", "2020-12"),
        ("2020 Q4 to 2020 Q2", "2020-04", "2020-12"),
        ("2020 Q4 - 2020 Q2", "2020-04", "2020-12"),
    ],
)
def test_descending_expanded_periods(query, first, last):
    check_period(query, query, (first, last))


@pytest.mark.parametrize(
    ("query", "first", "last"),
    [
        ("2019年底到2020年上半年", "2019", "2020-06"),
        ("2019年初到2020年第1季", "2019", "2020-03"),
    ],
)
def test_a_range_can_name_a_part_of_a_year_at_each_end(query, first, last):
    check_period(query, query, (first, last))


@pytest.mark.parametrize(
    "query", ["2020年5月1日-5號測站的水質", "2020年5月1日到4號公園的水質"]
)
def test_the_number_of_a_station_is_no_day(query):
    check_period(query, "2020年5月1日", ("2020-05-01", "2020-05-01"))


@pytest.mark.parametrize(
    ("query", "first", "last"),
    [
        ("2019 Q4 to 2020 Q1", "2019-10", "2020-03"),
        ("2020年上半年至2021年下半年", "2020-01", "2021-12"),
        ("2020 Q4 to 2020 Q2", "2020-04", "2020-12"),
        ("2020年下半年到2020年上半年", "2020-01", "2020-12"),
    ],
)
def test_file_coverage_joins_expanded_periods(query, first, last):
    check_period(query, query, (first, last))
    check_file_period(query, first, last)


def check_file_period(query, first, last):
    row = Resource(
        name="rain.csv",
        format="CSV",
        link=None,
        has_file_url=False,
        description=f"涵蓋期間：{query}",
        created="",
        modified="",
        size=None,
        version_date=None,
        version_tag=None,
        family="rain",
    )
    interval, source, _ = _resource_interval(row)
    assert source == "description"
    assert interval.compile() == (date_bounds(first)[0], date_bounds(last)[1])


def test_invalid_shared_day_leaves_the_first_date_readable():
    query = "找2020年1月1日至十十日的雨量"
    day = "2020-01-01"
    check_period(query, "2020年1月1日", (day, day))
    assert stated_civil_periods(query) == {date_bounds(day)[:2]}


@pytest.mark.parametrize("ending", range(1, 32))
@pytest.mark.parametrize("sentence", ["{}的水質", "Water quality in {}"])
def test_month_or_invalid_date(ending, sentence):
    phrase = f"2018-{ending:02d}"
    query = sentence.format(phrase)
    if ending <= 12:
        check_period(query, phrase, (phrase, phrase))
    else:
        assert calendar_text(query).reason == "invalid_date"
        check_period(query, phrase, ())


@pytest.mark.parametrize(
    ("query", "phrase", "first", "last"),
    [
        (
            "找 2024 年《本年度績效》計畫的資料",
            "2024 年",
            "2024",
            "2024",
        ),
        ("去年冬季", "去年冬季", "2023-12", "2024-02"),
        ("去年四季的降水", "去年", "2023", "2023"),
        ("WEEK-TO-DATE", "WEEK-TO-DATE", "2024-02-26", "2024-02-29"),
        ("YEAR-TO-DATE", "YEAR-TO-DATE", "2024-01-01", "2024-02-29"),
        ("last five years", "last five years", "2019-02-28", "2024-02-29"),
        ("last year", "last year", "2023", "2023"),
        ("2018 to 19", "2018 to 19", "2018", "2019"),
        ("2018-32", "2018-32", "2018", "2032"),
    ],
)
def test_fallback_and_commit(query, phrase, first, last):
    check_period(query, phrase, (first, last))


def searched(query):
    mentions, state = read_mentions(query, CLOCK), SearchState()
    roles = plain_roles(query, mentions, state)
    return apply_roles(state, mentions, roles, query, "new_search").state


@pytest.mark.parametrize(
    ("phrase", "first", "last"),
    [
        ("去年底", "2023", "2023"),
        ("今年初", "2024", "2024"),
        ("前年末", "2022", "2022"),
        ("大前年底", "2021", "2021"),
        ("去年年底", "2023", "2023"),
        ("2019年底", "2019", "2019"),
        ("2019 年 底", "2019", "2019"),
        ("二〇一九年底", "2019", "2019"),
        ("108年年初", "2019", "2019"),
        ("上個月底", "2024-01", "2024-01"),
        ("2019年3月初", "2019-03", "2019-03"),
        ("2018年底到去年初", "2018", "2023"),
        ("去年底至今年初", "2023", "2024"),
        ("去年底到現在", "2023-01-01", "2024-02-29"),
    ],
)
@pytest.mark.parametrize("sentence", ["{}的雨量", "雨量{}", "{} 雨量"])
def test_the_edge_of_a_period_is_searched_as_the_whole_period(
    sentence, phrase, first, last
):
    query = sentence.format(phrase)
    check_period(query, phrase, (first, last))
    assert searched(query).topic == "雨量"


@pytest.mark.parametrize(
    ("query", "start", "end"),
    [
        ("去年底以前的雨量", None, "2023"),
        ("2019年底前的雨量", None, "2019"),
        ("110年底前的雨量", None, "2021"),
        ("111年初後的雨量", "2022", None),
        ("2019年底以後的雨量", "2019", None),
        ("去年底後的雨量", "2023", None),
        ("去年底之後的雨量", "2023", None),
        ("去年底起的雨量", "2023", None),
        ("從2019年初開始的雨量", "2019", None),
        ("從2019年初开始的雨量", "2019", None),
    ],
)
def test_the_edge_of_a_year_can_open_a_period(query, start, end):
    state = searched(query)
    assert (state.time.start, state.time.end) == (start, end)
    assert state.topic == "雨量"


def test_a_short_year_keeps_the_distinction_from_a_duration():
    assert searched("110年前的雨量").time.start == "1914"
    assert not searched("110年底前後的雨量").time


@pytest.mark.parametrize(
    ("query", "start", "end"),
    [
        ("去年底到今年初前的雨量", "2023", "2024"),
        ("2015 到 2017 年初前的雨量", "2015", "2017"),
        ("2018到2020年底前的雨量", "2018", "2020"),
        ("2018年底至民國109年底後的雨量", "2018", "2020"),
        ("2018年到2020年3月底前的雨量", "2018", "2020-03"),
        ("2018年底到2020年底以前的雨量", "2018", "2020"),
        ("2018年起到2020年底前的雨量", "2018", "2020"),
        ("前年末到去年底后的雨量", "2022", "2023"),
        ("上個月到這個月初前的雨量", "2024-01", "2024-02"),
        ("民國108年到 109年底前的雨量", "2019", "2020"),
    ],
)
def test_the_edge_of_the_last_year_keeps_the_start_of_a_range(
    query, start, end
):
    state = searched(query)
    assert (state.time.start, state.time.end) == (start, end)
    assert state.topic == "雨量"


@pytest.mark.parametrize("join", ["及", "和", "與", "与", "或", "、"])
def test_two_periods_keep_their_edges(join):
    first, last = read_mentions(f"去年底{join}今年初的雨量", CLOCK)
    assert (first.text, last.text) == ("去年底", "今年初")


def test_an_edge_does_not_shift_what_follows():
    year, file = read_mentions("2019年底CSV", CLOCK)
    assert (year.text, file.text) == ("2019年底", "CSV")
    _, years = read_mentions("去年底，五年內的雨量", CLOCK)
    assert (years.text, years.values) == (
        "五年內",
        ("2019-02-28", "2024-02-29"),
    )


@pytest.mark.parametrize(
    "title", ["「2019年底到2020年初」", "《2019年底》", "“2019年底”"]
)
@pytest.mark.parametrize("sentence", ["{}", "找標題有{}的資料"])
def test_the_edge_of_a_year_in_a_title_is_no_filter(sentence, title):
    query = sentence.format(title)
    before = SearchState(topic="珊瑚礁", time={"start": "2018", "end": "2018"})
    mentions = read_mentions(query, CLOCK, "2018")
    roles = plain_roles(query, mentions, before)
    state = apply_roles(before, mentions, roles, query, "refine").state
    assert state.time == before.time
    assert not searched(query).time


@pytest.mark.parametrize("subject", ["底泥調查", "底棲生物", "初級生產力"])
@pytest.mark.parametrize("year", ["去年", "2019年"])
def test_a_subject_keeps_its_first_character_behind_a_year(year, subject):
    state = searched(year + subject)
    assert state.time
    assert state.topic == subject


@pytest.mark.parametrize(
    "period",
    [
        "in the past 5 years",
        "over the last decade",
        "during the last year",
        "in the 1990s",
        "in the year 2019",
        "the year 2019",
        "since the 1990s",
        "after the 1990s",
        "before the 1990s",
        "at the start of 2019",
        "at the end of 2019",
        "by the end of 2019",
        "within the last year",
        "until the end of last year",
        "from the beginning of last year",
    ],
)
def test_the_words_that_lead_to_a_period_leave_the_subject(period):
    state = searched(f"rain {period}")
    assert state.time
    assert state.topic == "rain"


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("maps of the 2019 flood", "maps of the flood"),
        ("maps of the 2019 flood and rain", "maps of the flood and rain"),
        ("the last glacier in the last decade", "the last glacier"),
        ("the end of the road in 2018", "the end of the road"),
        ("the last glacier", "the last glacier"),
        ("the last 5 glaciers", "the last 5 glaciers"),
        ("the previous owner of the land", "the previous owner of the land"),
    ],
)
def test_an_article_of_the_subject_stays(query, topic):
    assert searched(query).topic == topic


@pytest.mark.parametrize(
    ("query", "phrase", "first", "last"),
    [
        ("2015-20年水質", "2015-20年", "2015", "2020"),
        ("2018-20年", "2018-20年", "2018", "2020"),
        ("2015-16學年度", "2015-16", "2015", "2016"),
        ("2010-12年雨量", "2010-12年", "2010", "2012"),
        ("2010-15年", "2010-15年", "2010", "2015"),
        ("2023年春季到秋季", "2023年", "2023", "2023"),
        ("2023年夏季至冬季", "2023年", "2023", "2023"),
    ],
)
def test_written_year_ranges(query, phrase, first, last):
    check_period(query, phrase, (first, last))


def test_a_date_of_publication_leaves_the_covered_year_alone():
    query = "rain covering 2019 but published in 2020"
    covered, published = read_mentions(query, CLOCK)
    assert covered.values == ("2019", "2019")
    assert "include" in allowed_roles(covered, SearchState())
    assert not published.values


def test_nearest_owns_only_its_own_recency_word():
    _, spans, _, _ = read_area("「淡水區最近的氣象測站」")
    assert not spans
    query = "淡水區最近的氣象測站"
    (place,) = read_mentions(query)
    assert (place.field, place.text, place.cue) == (
        "place",
        "淡水區",
        "nearby",
    )
    for mixed in (query + "，最近的潮位", "最近的潮位，" + query):
        mentions = read_mentions(mixed)
        assert sorted((m.field, m.text) for m in mentions) == [
            ("place", "淡水區"),
            ("time", "最近"),
        ]
        state = SearchState()
        roles = plain_roles(mixed, mentions, state)
        applied = apply_roles(state, mentions, roles, mixed, "new_search")
        expected = (
            "氣象測站, 潮位" if mixed.startswith("淡水") else "潮位, 氣象測站"
        )
        assert applied.state.topic == expected
