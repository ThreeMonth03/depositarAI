"""Run one property test without a test-level database setting."""

from hypothesis import given
from hypothesis import strategies as st


@given(st.integers())
def test_integers_round_trip(value):
    assert int(str(value)) == value
