"""Compare civil periods and the roles of the words that name them."""

from datetime import date

from hypothesis import given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.dates.calendar import calendar_text
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.retrieval.conditions import (
    executable_conditions,
    public_conditions,
)
from depositarai.conditions.predicates import project
from depositarai.conditions.query import classify_parts
from tests.support.dataset_fixtures import condition_document

DAYS = st.dates(date(1912, 1, 1), date(2100, 12, 31))


def _overlap(start, end, first, last):
    record = project(condition_document(start, end))
    query = {"time": {"start": first, "end": last}}
    public = public_conditions({**query, "formats": None, "extensions": None})
    assert public["time"]["relation"] == "overlaps"
    return classify_parts(record, executable_conditions(public))["time"]


@settings(max_examples=36)
@given(days=st.lists(DAYS, min_size=4, max_size=4))
def test_day_intervals_overlap_symmetrically_including_shared_ends(days):
    a, b = sorted(days[:2])
    c, d = sorted(days[2:])
    expected = "match" if max(a, c) <= min(b, d) else "outside"
    first, last = a.isoformat(), b.isoformat()
    start, end = c.isoformat(), d.isoformat()
    assert _overlap(first, last, start, end) == expected
    assert _overlap(start, end, first, last) == expected
    assert _overlap(first, last, last, last) == "match"


@settings(max_examples=32)
@given(day=DAYS)
def test_civil_precision_and_roc_year_agree(day):
    full = day.isoformat()
    for suffix, expected in (
        ("年", full[:4]),
        (f"年{day.month}月", full[:7]),
        (f"年{day.month}月{day.day}日", full),
    ):
        assert (
            calendar_text(f"民國{day.year - 1911}{suffix}").exact == expected
        )
        assert calendar_text(f"{day.year}{suffix}").exact == expected
        assert _overlap(full, full, expected, expected) == "match"


def _roles(message):
    return [
        (m.field, m.values, m.cue, m.run, m.alone, m.reversed_range)
        for m in read_mentions(message)
    ]


@settings(max_examples=16)
@given(
    place=st.sampled_from(["臺北", "臺南", "臺中"]),
    year=st.integers(2000, 2025),
    kind=st.sampled_from(["CSV", "TIFF", "PDF"]),
    template=st.sampled_from(
        [
            "{place}水質 {year}年 只要 {kind}",
            "{place}雨量 {year}年 不要 {kind}",
            "{place} soil data in {year}, only {kind}",
            "{place} rainfall {year}, no {kind}",
        ]
    ),
)
def test_typography_keeps_each_mention_and_its_role(
    place, year, kind, template
):
    text = template.format(place=place, year=year, kind=kind)
    wide = "".join(
        chr(ord(c) + 65248) if c.isascii() and c.isalnum() else c
        for c in text.lower()
    )
    variant = (
        wide.replace("臺", "台").replace(" ", "　  ").replace("年", " 年")
    )
    original = _roles(text)
    assert {role[0] for role in original} >= {"place", "time", "formats"}
    assert _roles(variant + "。") == original
    assert _roles(text + ".") == original


@settings(max_examples=16)
@given(
    year=st.integers(2000, 2025),
    half=st.sampled_from(("上", "下")),
    gap=st.sampled_from(("上 半年", "上半 年", "上 半 年")),
)
def test_spacing_keeps_the_half_year(year, half, gap):
    period = f"{year}年{half}半年"
    spaced = f"{year}年{gap.replace('上', half)}"
    assert _roles(spaced) == _roles(period)


@settings(max_examples=12)
@given(
    place=st.sampled_from(("Taipei", "Tainan", "New Taipei City")),
    subject=st.sampled_from(("rainfall", "水質", "CSV")),
)
def test_government_names_keep_their_place_in_the_subject(place, subject):
    query = f"{place} Government {subject}"
    assert _roles(query.lower()) == _roles(query.upper()) == _roles(query)


def test_spaced_half_year_is_one_period():
    assert _roles("2024年上半 年") == [
        ("time", ("2024-01", "2024-06"), "", 0, False, False)
    ]


def test_lowercase_government_does_not_exclude_the_city():
    assert _roles("Taipei, not taipei government reports") == [
        ("place", ("county:63000",), "", 0, False, False)
    ]
