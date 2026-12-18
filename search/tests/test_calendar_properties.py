"""Generated contracts for civil calendar text and coverage intervals."""

from calendar import isleap, monthrange
from datetime import date, timedelta

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from search.api.conversation.calendar import (
    calendar_text,
    literal_interval,
    ordered_range,
)
from search.api.conversation.calendar_ranges import (
    covering_range,
    period_touches,
    range_text,
)
from search.api.conversation.engine import (
    _condition_limits,
    _coverage_edit_interval,
)
from search.api.conversation.extract import (
    added_period,
    calendar_for_search,
    literal_search_time,
)
from search.api.conversation.planner_models import TurnPlan
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.api.shared.dates import Interval

pytestmark = pytest.mark.integration

ROC_EPOCH = 1911
JAPANESE_ERAS = {
    "明治": (date(1868, 10, 23), date(1912, 7, 29)),
    "大正": (date(1912, 7, 30), date(1926, 12, 24)),
    "昭和": (date(1926, 12, 25), date(1989, 1, 7)),
    "平成": (date(1989, 1, 8), date(2019, 4, 30)),
    "令和": (date(2019, 5, 1), date.max),
}
ERAS = st.sampled_from(tuple(JAPANESE_ERAS))
PRECISION = st.sampled_from((4, 7, 10))


def era_day(era, first_year, day):
    year = day.year - first_year + 1
    written = "元" if year == 1 else str(year)
    return f"{era}{written}年{day.month}月{day.day}日"


@settings(max_examples=48, derandomize=True, database=None)
@given(era=ERAS, data=st.data())
def test_japanese_era_years_round_trip_in_chronological_order(era, data):
    first, last = JAPANESE_ERAS[era]
    earlier = data.draw(st.integers(first.year, last.year - 1))
    later = data.draw(st.integers(earlier + 1, last.year))
    written = [f"{era}{year - first.year + 1}年" for year in (earlier, later)]
    start, end = str(earlier), str(later)
    assert literal_interval(f"{written[0]}到{written[1]}") == (start, end)
    for operand, expected in zip(written, (start, end), strict=True):
        parsed = calendar_text(operand)
        assert parsed.exact == expected
        assert literal_interval(parsed.query) == (expected, expected)


@settings(max_examples=48, derandomize=True, database=None)
@given(era=st.sampled_from(("民國", *JAPANESE_ERAS)), data=st.data())
def test_era_days_round_trip_through_normalized_gregorian_text(era, data):
    first, last = JAPANESE_ERAS.get(era, (date(1912, 1, 1), date.max))
    generated = data.draw(st.dates(first, last))
    for day in (first, generated, last):
        expected = day.isoformat()
        parsed = calendar_text(era_day(era, first.year, day))
        assert parsed.exact == expected
        assert literal_interval(parsed.query) == (expected, expected)
        normalized = calendar_text(parsed.query)
        assert (normalized.query, normalized.exact) == (parsed.query, expected)


@settings(max_examples=25, derandomize=True, database=None)
@given(era=ERAS, overshoot=st.integers(1, 100))
def test_japanese_eras_reject_outside_years_and_transition_days(
    era, overshoot
):
    first, last = JAPANESE_ERAS[era]
    invalid = [
        f"{era}0年",
        f"{era}{last.year - first.year + 1 + overshoot}年",
        era_day(era, first.year, first - timedelta(days=1)),
    ]
    if last < date.max:
        invalid.append(era_day(era, first.year, last + timedelta(days=1)))
    for written in invalid:
        parsed = calendar_text(written)
        assert parsed.reason == "invalid_date"
        assert parsed.exact is None
        assert literal_interval(written) is None


@settings(max_examples=48, derandomize=True, database=None)
@given(year=st.integers(1912, 9999))
@example(year=1912)
@example(year=2000)
@example(year=2100)
def test_roc_february_29_uses_gregorian_leap_year_rules(year):
    written = f"民國{year - ROC_EPOCH}年2月29日"
    parsed = calendar_text(written)
    if isleap(year):
        expected = date(year, 2, 29).isoformat()
        assert parsed.exact == expected
        assert literal_interval(written) == (expected, expected)
    else:
        assert parsed.reason == "invalid_date"
        assert parsed.exact is None
        assert literal_interval(written) is None


@settings(max_examples=48, derandomize=True, database=None)
@given(
    era=st.sampled_from(("民國", "西元")),
    year=st.one_of(st.integers(-999999, 0), st.integers(10000, 999999)),
    suffix=st.sampled_from(("年", "")),
)
@example(era="民國", year=18203, suffix="年")
@example(era="西元", year=-2024, suffix="年")
def test_explicit_civil_eras_reject_out_of_range_years(era, year, suffix):
    written = f"{era}{year}{suffix}"
    parsed = calendar_text(written)
    assert parsed.reason == "invalid_date"
    assert parsed.exact is None
    assert literal_interval(written) is None


@settings(max_examples=48, derandomize=True, deadline=None)
@given(
    year=st.integers(min_value=1, max_value=date.max.year - ROC_EPOCH),
    era=st.sampled_from(("民國", "民国", "中華民國", "R.O.C.")),
)
@example(year=1, era="民國")
@example(year=8088, era="民國")
def test_roc_year_round_trips_through_normalized_gregorian_text(year, era):
    gregorian = f"{year + ROC_EPOCH:04d}"
    parsed = calendar_text(f"{era}{year}年")
    assert parsed.exact == gregorian
    assert literal_interval(parsed.query) == (gregorian, gregorian)
    assert literal_interval(f"西元{year + ROC_EPOCH}年") == (
        gregorian,
        gregorian,
    )


@settings(max_examples=48, derandomize=True, deadline=None)
@given(year=st.integers(min_value=date.min.year, max_value=date.max.year))
@example(year=1)
@example(year=999)
@example(year=1000)
@example(year=1911)
@example(year=1912)
@example(year=9999)
def test_explicit_gregorian_year_round_trips_through_normalization(year):
    expected = f"{year:04d}"
    parsed = calendar_text(f"西元{year}年")
    assert parsed.exact == expected
    assert literal_interval(parsed.query) == (expected, expected)


@settings(max_examples=32, derandomize=True, deadline=None)
@given(year=st.integers(min_value=8089, max_value=9999))
@example(year=8089)
def test_roc_years_beyond_the_gregorian_limit_are_invalid(year):
    assert calendar_text(f"民國{year}年").reason == "invalid_date"


@settings(max_examples=48, derandomize=True, deadline=None)
@given(
    years=st.lists(
        st.integers(min_value=1912, max_value=9999),
        min_size=2,
        max_size=2,
        unique=True,
    )
)
@example(years=[1912, 9999])
def test_mixed_era_ranges_are_ordered_by_gregorian_year(years):
    first, last = sorted(years)
    roc, civil = f"民國{first - ROC_EPOCH}年", f"西元{last}年"
    bounds = (str(first), str(last))
    assert literal_interval(f"{roc}到{civil}") == bounds
    backwards = f"{civil}到{roc}"
    assert literal_interval(backwards) is None
    correction = ordered_range(backwards)
    assert correction is not None
    assert correction.bounds == bounds
    assert literal_interval(correction.query) == bounds
    assert ordered_range(correction.query) is None


@settings(max_examples=64, derandomize=True, deadline=None)
@given(day=st.dates(), precision=st.sampled_from((4, 7, 10)))
@example(day=date.min, precision=4)
@example(day=date(111, 1, 1), precision=10)
@example(day=date.max, precision=10)
def test_displayed_single_dates_round_trip_at_the_original_precision(
    day, precision
):
    endpoint = day.isoformat()[:precision]
    assert literal_interval(range_text(endpoint, endpoint)) == (
        endpoint,
        endpoint,
    )


@settings(max_examples=64, derandomize=True, deadline=None)
@given(
    first=st.dates(),
    last=st.dates(),
    precisions=st.tuples(
        st.sampled_from((4, 7, 10)), st.sampled_from((4, 7, 10))
    ),
)
@example(first=date(2000, 1, 1), last=date(2001, 1, 1), precisions=(4, 4))
@example(first=date.min, last=date.max, precisions=(7, 10))
def test_displayed_ranges_round_trip_at_both_endpoint_precisions(
    first, last, precisions
):
    early, late = sorted((first, last))
    start = early.isoformat()[: precisions[0]]
    end = late.isoformat()[: precisions[1]]
    displayed = range_text(start, end)
    normalized = calendar_text(displayed).query
    assert calendar_text(normalized).query == normalized
    assert literal_interval(displayed) == (start, end)
    assert literal_interval(normalized) == (start, end)


@settings(max_examples=64, derandomize=True, deadline=None)
@given(
    dates=st.tuples(st.dates(), st.dates(), st.dates(), st.dates()),
    open_end=st.sampled_from(("neither", "start", "end")),
)
def test_covering_range_contains_both_periods_and_preserves_open_ends(
    dates, open_end
):
    first, last = sorted(dates[:2])
    added_first, added_last = sorted(dates[2:])
    current = Interval(
        start=None if open_end == "start" else first.isoformat(),
        end=None if open_end == "end" else last.isoformat(),
    )
    added = (added_first.isoformat(), added_last.isoformat())
    start, end = covering_range(current, added)
    assert (start is None, end is None) == (
        current.start is None,
        current.end is None,
    )
    expanded = Interval(start=start, end=end)
    assert expanded.compile() == (
        (date.min if start is None else min(first, added_first)).toordinal(),
        (date.max if end is None else max(last, added_last)).toordinal(),
    )
    assert covering_range(expanded, added) == (start, end)


@settings(max_examples=48, derandomize=True, deadline=None)
@given(
    year=st.integers(min_value=1, max_value=9999),
    offset=st.integers(min_value=-2, max_value=2),
    open_start=st.booleans(),
)
def test_periods_touch_through_the_day_after_a_coarse_end(
    year, offset, open_start
):
    end = date(year, 6, 30)
    day = date.fromordinal(end.toordinal() + offset).isoformat()
    current = Interval(
        start=None if open_start else f"{year:04d}",
        end=f"{year:04d}-06",
    )
    assert current.compile()[1] == end.toordinal()
    assert period_touches(current, (day, day)) == (offset <= 1)


@settings(max_examples=48, derandomize=True, database=None)
@given(day=st.dates(), precision=PRECISION, lower=st.booleans())
def test_literal_open_ranges_keep_the_missing_endpoint(day, precision, lower):
    endpoint = day.isoformat()[:precision]
    operand = range_text(endpoint, endpoint)
    query = f"since {operand}" if lower else f"{operand}以前"
    request = TurnRequest(query=query)
    interval = literal_search_time(
        request.query, request, calendar_for_search(request.query)
    )
    assert interval is not None
    assert (interval.start, interval.end) == (
        (endpoint, None) if lower else (None, endpoint)
    )


def expanded_day(day, precision, *, end):
    if precision == 4:
        return date(day.year, 12, 31) if end else date(day.year, 1, 1)
    if precision == 7:
        last = monthrange(day.year, day.month)[1]
        return day.replace(day=last if end else 1)
    return day


@settings(max_examples=64, derandomize=True, database=None)
@given(
    dates=st.tuples(st.dates(), st.dates(), st.dates(), st.dates()),
    precisions=st.tuples(PRECISION, PRECISION, PRECISION, PRECISION),
)
def test_widening_mixed_precision_intervals_keeps_every_covered_day(
    dates, precisions
):
    first, last = sorted(dates[:2])
    added_first, added_last = sorted(dates[2:])
    endpoints = tuple(
        day.isoformat()[:precision]
        for day, precision in zip(
            (first, last, added_first, added_last), precisions, strict=True
        )
    )
    current = Interval(start=endpoints[0], end=endpoints[1])
    added = (endpoints[2], endpoints[3])
    bounds = covering_range(current, added)
    widened = Interval(start=bounds[0], end=bounds[1])
    low = min(
        expanded_day(first, precisions[0], end=False),
        expanded_day(added_first, precisions[2], end=False),
    )
    high = max(
        expanded_day(last, precisions[1], end=True),
        expanded_day(added_last, precisions[3], end=True),
    )
    assert widened.compile() == (low.toordinal(), high.toordinal())
    assert covering_range(widened, added) == bounds


@settings(max_examples=48, derandomize=True, database=None)
@given(start=st.integers(1000, 2997), data=st.data())
def test_excluding_then_adding_an_interior_year_keeps_the_continuous_range(
    start, data
):
    end = data.draw(st.integers(start + 2, 2999))
    excluded = data.draw(st.integers(start + 1, end - 1))
    state = SearchState(
        topic="河川", time=Interval(start=str(start), end=str(end))
    )
    plan = TurnPlan(
        action="refine",
        topic=None,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )
    limits = _condition_limits(f"{start}至{end}年，不含{excluded}年")
    assert limits.warning.items[0]["params"] == {
        "kind": "exclude_year",
        "year": excluded,
    }
    after_exclusion = limits.apply(plan, state).apply(state)
    assert after_exclusion == state
    operand = added_period(f"再加上 {excluded} 年")
    assert operand == (str(excluded), str(excluded))
    assert _coverage_edit_interval(operand, after_exclusion.time, True) == (
        state.time
    )
