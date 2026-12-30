"""Compare civil periods and the roles of the words that name them."""

from datetime import date

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.dates.calendar import calendar_text
from depositarai.api.conversation.turn import wording
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import narrowed
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval import index
from depositarai.api.retrieval.conditions import (
    executable_conditions,
    public_conditions,
)
from depositarai.conditions.predicates import combine, condition_fields
from depositarai.conditions.query import classify_parts
from tests.support.dataset_fixtures import condition_document

KINDS = st.sampled_from(("CSV", "PDF", "GPKG"))
DAYS = st.dates(date(1912, 1, 1), date(2100, 12, 31))


def _overlap(start, end, first, last):
    record = condition_fields(condition_document(start, end))
    query = {"time": {"start": first, "end": last}}
    public = public_conditions({**query, "formats": None, "extensions": None})
    assert public["time"]["relation"] == "overlaps"
    return classify_parts(record, executable_conditions(public))["time"]


@given(
    st.lists(
        st.sampled_from(
            (
                "那麼",
                "也",
                "不要",
                "想要",
                "想",
                "about",
                "and",
                "the",
                "that",
                "水",
                "data",
                "’s",
                " ",
                "，",
                "no longer",
                "only",
                "限定",
            )
        )
    ).map("".join)
)
def test_words_that_only_connect_leave_nothing(text):
    rest = wording._CONNECTING.sub("", text)
    assert wording.is_connecting(text) == (not rest)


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


def _read(question, topic, role="include", *, labels=(), field="formats"):
    mentions = read_mentions(question, publisher_labels=labels)
    roles = {
        str(i): role if m.field == field else "include"
        for i, m in enumerate(mentions, 1)
    }
    state = apply_roles(
        SearchState(), mentions, roles, topic, "new_search"
    ).state
    return executable_conditions(public_conditions(state.model_dump()))


def _eligible(conditions, kind):
    # One station in Tainan. The place restriction should rule it out even
    # when its file matches. Use a different format for the exclusion case.
    meta = condition_document(formats=[kind])
    meta["inferred_county"] = "67000"
    members = None
    if "place" in conditions:
        members = index.code_area_members(
            {"station": meta}, conditions["place"]
        )
    parts = index.condition_parts("station", meta, conditions, members)
    return combine(parts.values()) != "outside"


@settings(max_examples=24)
@example(
    city=("Taipei", "臺北"),
    year=None,
    kind="CSV",
    words=("only", "只要", "include"),
)
@given(
    city=st.sampled_from(
        [
            ("Taipei", "臺北"),
            ("New Taipei City", "新北市"),
            ("Taichung", "臺中"),
        ]
    ),
    year=st.one_of(st.none(), st.integers(2000, 2025)),
    kind=KINDS,
    words=st.sampled_from(
        [("only", "只要", "include"), ("excluding", "排除", "exclude")]
    ),
)
def test_two_languages_commit_the_same_explicit_conditions(
    city, year, kind, words
):
    en, zh = city
    english, chinese, role = words
    subject = f"rainfall in {year}" if year else "rainfall"
    topic = f"{year}年雨量" if year else "雨量"
    files = f"{english} {kind}"
    expected = _read(f"{topic}，只看{zh}，{chinese}{kind}", "雨量", role)
    assert expected["place"].startswith("county:")
    assert expected["formats"][role] == [kind]
    assert ("time" in expected) == (year is not None)
    assert (
        _read(f"{subject}, only {en}, {files}", "rainfall", role) == expected
    )
    actual = _read(f"{subject}, {en} only, {files}", "rainfall", role)
    other = "PDF" if kind == "CSV" else "CSV"
    declared = kind if role == "include" else other
    assert not _eligible(expected, declared)
    assert not _eligible(actual, declared), actual
    assert actual == expected


@pytest.mark.parametrize(
    ("question", "cue"),
    [
        ("Taipei only, not Tainan", "only"),
        ("Taipei only，CSV", "only"),
        ("Taipei only . CSV", "only"),
        ("Taipei only and CSV", "only"),
        ("not (rain, snow) Taipei only and CSV", ""),
        ("Taipei only for rain and CSV", ""),
        ("(Taipei only), CSV", "only"),
        ("not only Taipei, CSV", ""),
        ("not (rain, snow) Taipei only, CSV", ""),
        ("not (e.g. rain) Taipei only, CSV", ""),
        ("not (e.g. rain) only Taipei, CSV", ""),
        ("not rain. Taipei only, CSV", "only"),
        ("not (rain, snow) only Taipei, CSV", ""),
        ("not 2.5 km, Taipei only, CSV", ""),
        ("Taipei only for rainfall, CSV", ""),
    ],
)
def test_place_restriction_keeps_its_negation_scope(question, cue):
    taipei = read_mentions(question)[0]
    assert taipei.text == "Taipei"
    assert taipei.cue == cue
    if question == "Taipei only, not Tainan":
        assert read_mentions(question)[1].cue == "exclude"


@settings(max_examples=12)
@given(year=st.integers(2000, 2025), kind=KINDS)
def test_not_just_a_year_does_not_reject_it(year, kind):
    def read(word):
        return _read(f"rainfall, not {word} {year}, only {kind}", "rainfall")

    expected = read("only")
    assert expected["time"]["start"] == f"{year}-01-01"
    assert read("just") == expected


@settings(max_examples=12)
@given(
    label=st.sampled_from(("River Lab", "Bay Lab", "North Station")),
    kind=KINDS,
    comma=st.sampled_from((", ", "，")),
)
def test_publisher_only_keeps_the_complete_catalog_label(label, kind, comma):
    phrase = f"published by {label}"
    expected = _read(
        f"rainfall, only {phrase}{comma}{kind}", "rainfall", labels=[label]
    )
    assert expected["publisher"]["include"] == [label]
    actual = _read(
        f"rainfall, {phrase} only{comma}{kind}", "rainfall", labels=[label]
    )
    assert actual == expected


def test_only_can_be_part_of_the_publishers_name():
    labels = ["River Lab", "River Lab Only"]
    (item,) = read_mentions(
        "published by River Lab Only", publisher_labels=labels
    )
    assert item.values == ("River Lab Only",)


@settings(max_examples=16)
@given(
    year=st.integers(2000, 2025),
    kind=KINDS,
    words=st.sampled_from(
        [
            ("since {}", "{} onwards", "{}年之後", "start"),
            ("until {}", "{} or earlier", "{}年以前", "end"),
        ]
    ),
)
def test_open_year_bounds_survive_a_second_condition(year, kind, words):
    before, after, chinese, endpoint = words
    expected = _read(f"雨量，{chinese.format(year)}，只要{kind}", "雨量")
    assert expected["time"][endpoint].startswith(str(year))
    for order in (before, after):
        query = f"rainfall, {order.format(year)}, only {kind}"
        assert _read(query, "rainfall") == expected


@settings(max_examples=24)
@example(field="publisher", words=("exclude {}", "{} excluded"))
@example(field="publisher", words=("not {}", "{} not wanted"))
@example(field="licence", words=("不要{}", "{}不要"))
@example(field="place", words=("不要{}", "{}不要"))
@example(field="time", words=("不要{}", "{}不要"))
@example(field="publisher", words=("不要{}", "{}不要"))
@example(field="formats", words=("不要{}", "{}不要"))
@given(
    field=st.sampled_from(
        ("place", "time", "formats", "licence", "publisher")
    ),
    words=st.sampled_from(
        [
            ("exclude {}", "{} excluded"),
            ("without {}", "{} not wanted"),
            ("no {}", "{} not wanted"),
            ("not {}", "{} not wanted"),
            ("except {}", "{} excluded"),
            ("不要{}", "{}不要"),
            ("排除{}", "{}排除"),
        ]
    ),
)
def test_refusals_belong_to_their_value_in_both_orders(field, words):
    before, after = words
    chinese = not before.isascii()
    value = {
        "place": "臺北" if chinese else "Taipei",
        "time": "2020年" if chinese else "2020",
        "formats": "PDF",
        "licence": "CC BY",
        "publisher": "水利署發布" if chinese else "published by River Lab",
    }[field]
    topic, sep = ("雨量", "，") if chinese else ("rainfall", ", ")
    tail = "CSV"
    if field == "formats":
        tail = "2024年" if chinese else "in 2024"
    conditions = []
    for order in (before, after):
        question = sep.join((topic, order.format(value), tail))
        conditions.append(
            _read(
                question,
                topic,
                "exclude",
                labels=["River Lab", "水利署"],
                field=field,
            )
        )
    assert conditions[0] == conditions[1]
    if field == "publisher":
        label = "水利署" if chinese else "River Lab"
        assert conditions[0]["publisher"]["exclude"] == [label]
    if field == "formats":
        assert conditions[0]["formats"]["exclude"] == ["PDF"]
        assert conditions[0]["time"]["start"] == "2024-01-01"
    else:
        assert conditions[0]["formats"]["include"] == ["CSV"]


@settings(max_examples=18)
@given(
    value=st.sampled_from(("2020", "CC BY", "PDF")),
    words=st.sampled_from(
        [
            ("only {}", "{} only"),
            ("just {}", "{} only"),
            ("prefer {}", "{} preferred"),
            ("ideally {}", "{} ideally"),
            ("只要{}", "{}就好"),
            ("只看{}", "{}就好"),
            ("最好{}", "{}為主"),
        ]
    ),
)
def test_moving_a_cue_keeps_the_next_condition(value, words):
    chinese = not words[0].isascii()
    topic, sep = ("雨量", "，") if chinese else ("rainfall", ", ")
    if chinese and value == "2020":
        value += "年"
    tail = "2024" if value == "PDF" else "CSV"
    before, after = (
        _read(sep.join((topic, order.format(value), tail)), topic)
        for order in words
    )
    assert before == after
    assert before["formats"]["include"] == ["PDF" if value == "PDF" else "CSV"]
    if value == "PDF":
        assert before["time"]["start"] == "2024-01-01"


@settings(max_examples=12)
@given(
    kind=KINDS,
    words=st.sampled_from(
        [
            ("prefer Taipei", "Taipei preferred"),
            ("ideally Taipei", "Taipei ideally"),
            ("最好臺北", "臺北為主"),
            ("除了臺北以外", "臺北以外"),
        ]
    ),
)
def test_place_preferences_and_exceptions_keep_the_file(kind, words):
    role = "exclude" if words[0].startswith("除了") else "include"
    results = [
        _read(f"rainfall, {order}, {kind}", "rainfall", role, field="place")
        for order in words
    ]
    assert results[0] == results[1]
    assert "place" not in results[0]
    assert results[0]["formats"]["include"] == [kind]


def _refine(query, roles, **conditions):
    state = SearchState.model_validate({"topic": "tides", **conditions})
    return apply_roles(state, read_mentions(query), roles, None, "refine")


@pytest.mark.parametrize("query", ["非商用", "non-commercial use"])
def test_adding_licences_can_extend_a_partial_match(query):
    result = _refine(query, {"1": "also"}, licence={"include": ["open"]})
    assert result.state.licence.include == ["open", "cc-by-nc-sa"]
    assert not result.notices


@pytest.mark.parametrize(
    "query", ["可商用的 GFDL 潮位", "commercial use GFDL tides"]
)
def test_an_empty_licence_cannot_narrow_a_group(query):
    roles = {"1": "include", "2": "include"}
    labels = {"one": {"licence": ("open", "cc-by")}}
    mentions = narrowed(read_mentions(query), roles, labels)
    result = apply_roles(SearchState(), mentions, roles, "tides", "new_search")
    assert "open" in result.state.licence.include


@pytest.mark.parametrize(
    "query",
    ["CC BY maps or reports for commercial use", "可商用的地圖或報告，CC BY"],
)
def test_or_between_two_subjects_does_not_join_the_licences(query):
    """The narrower licence wins, as without the second subject."""
    roles = {"1": "include", "2": "include"}
    labels = {
        "one": {"licence": ("open", "cc-by")},
        "two": {"licence": ("open",)},
    }
    mentions = narrowed(read_mentions(query), roles, labels)
    assert [item.values for item in mentions] == [("cc-by",), ("cc-by",)]


def test_a_lunar_date_cannot_replace_half_of_a_mixed_request():
    result = _refine("農曆正月初一或2020年", {"1": "include", "2": "include"})
    assert result.state == SearchState(topic="tides")
    assert "2020" in result.notices[0]
    assert "正月初一" in result.notices[0]


@pytest.mark.parametrize("query", ["不要 CC BY", "no CC BY"])
def test_refusing_the_licence_in_force_changes_nothing_and_says_so(query):
    result = _refine(query, {"1": "exclude"}, licence={"include": ["cc-by"]})
    assert result.state.licence.include == ["cc-by"]
    assert "CC BY" in result.notices[0]
