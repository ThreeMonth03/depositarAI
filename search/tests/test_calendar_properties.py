"""Generated contracts for civil calendar text and coverage intervals."""

from datetime import date

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from search.api.conversation.calendar import (
    calendar_text,
    covering_range,
    literal_interval,
    ordered_range,
    period_touches,
    range_text,
)
from search.api.shared.dates import Interval

pytestmark = pytest.mark.integration

ROC_EPOCH = 1911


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
    assert literal_interval(range_text(start, end)) == (start, end)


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
