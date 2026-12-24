"""Generated contracts for civil calendar text."""

from hypothesis import example, given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.dates.calendar import calendar_text


@settings(max_examples=32)
@given(year=st.integers(min_value=8089, max_value=9999))
@example(year=8089)
def test_roc_years_beyond_the_gregorian_limit_are_invalid(year):
    assert calendar_text(f"民國{year}年").reason == "invalid_date"
