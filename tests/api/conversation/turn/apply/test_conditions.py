"""Check the filters committed, retained or cleared by a plan."""

import pytest

from depositarai.api.conversation.commit import turn_notices
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.notice_codes import NoticeText
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.applied import (
    HUALIEN,
    IBIS,
    YILAN,
    conditions,
    run,
)
from tests.api.conversation.fixtures.mentions import CLOCK

SIX = {"start": "2006", "end": "2006"}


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


def test_a_new_search_does_not_borrow_the_year_it_ends():
    mentions = read_mentions("白鷺鷥，3月", CLOCK, "2006")
    state = SearchState.model_validate({"topic": "朱鷺", "time": SIX})
    for kind, period in (("refine", "2006-03/2006-03"), ("new_search", None)):
        roles = {"1": "include"}
        applied = apply_roles(state, mentions, roles, "白鷺鷥", kind)
        assert conditions(applied.state).get("time") == period
        assert bool(applied.notices) == (period is None)


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        ("March 2020", "2020-03/2020-03"),
        ("Q2 2020", "2020-04/2020-06"),
        ("October of last year", "2024-10/2024-10"),
    ],
)
def test_a_new_search_keeps_a_year_that_follows_its_month(period, expected):
    state = {"topic": "朱鷺", "time": SIX}
    query = f"otters, {period}"
    applied = run(query, ["include"], "otters", "new_search", state)
    assert conditions(applied.state) == {"time": expected}
    assert applied.notices == ()


@pytest.mark.parametrize("topic", ["朱鷺", "水獺"])
def test_a_new_search_ends_the_search_in_force(topic):
    applied = run("重新找宜蘭的", ["include"], topic, "new_search", IBIS)
    assert applied.state == SearchState(topic=topic).with_place(
        f"prefer:{YILAN}"
    )


def test_new_search_drops_the_conditions_in_force():
    applied = run("CSV 的水獺", ["also"], "水獺", "new_search", IBIS)
    assert applied.state == SearchState.model_validate(
        {"topic": "水獺", "formats": {"include": ["CSV"]}}
    )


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
