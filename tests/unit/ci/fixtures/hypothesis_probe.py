"""Run one property test without a test-level database setting."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.unit


@given(st.integers())
def test_integers_round_trip(value):
    assert int(str(value)) == value
