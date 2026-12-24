"""Generated contracts for civil calendar text and coverage intervals."""

from calendar import monthrange
from datetime import date

from hypothesis import example, given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.dates.calendar import calendar_text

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


@settings(max_examples=32, derandomize=True, deadline=None)
@given(year=st.integers(min_value=8089, max_value=9999))
@example(year=8089)
def test_roc_years_beyond_the_gregorian_limit_are_invalid(year):
    assert calendar_text(f"民國{year}年").reason == "invalid_date"


def expanded_day(day, precision, *, end):
    if precision == 4:
        return date(day.year, 12, 31) if end else date(day.year, 1, 1)
    if precision == 7:
        last = monthrange(day.year, day.month)[1]
        return day.replace(day=last if end else 1)
    return day
