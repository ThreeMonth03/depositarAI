"""Apply the written limits to one condition at a time."""

import pytest

from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.applied import (
    IBIS,
    conditions,
    omitted_labels,
    run,
)
from tests.api.conversation.fixtures.mentions import CLOCK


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


def test_ends_in_the_wrong_order_are_not_swapped():
    applied = run("2018、2012 的朱鷺", ["from", "until"], "朱鷺", "new_search")
    assert conditions(applied.state) == {}
    assert applied.notices == ("未套用的條件：2018、2012。",)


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


def test_a_removal_that_a_kept_limit_overrules_gets_a_notice():
    """Without a role, the language in force would need none."""
    state = {"topic": "朱鷺", "language": {"include": ["eng"]}}
    query = "語言照舊，找英文的朱鷺"
    for role, notices in (("remove", 1), ("unsure", 0)):
        applied = run(query, [None, role], state=state)
        assert conditions(applied.state) == {"language": "eng"}
        assert len(applied.notices) == notices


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
    "query",
    [
        "英文版 授權改成 CC BY",
        "English version change the licence to CC BY",
        "CSV 授權換成 CC BY",
    ],
)
def test_a_change_of_the_licence_can_follow_another_condition(query):
    state = {"topic": "朱鷺", "licence": {"include": ["open"]}}
    applied = run(query, ["include", "also"], state=state)
    assert conditions(applied.state)["licence"] == "cc-by"


def test_a_language_replaces_only_the_one_that_the_message_names():
    state = {"topic": "朱鷺", "language": {"include": ["eng", "jpn"]}}
    applied = run("把英文換成中文", ["remove", "also"], state=state)
    assert conditions(applied.state) == {"language": "jpn|zho"}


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
