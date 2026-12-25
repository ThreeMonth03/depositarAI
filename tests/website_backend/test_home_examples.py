"""Check that the home page's example searches state exact conditions."""

import pytest

from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.site import BUILT_IN


@pytest.mark.parametrize("language", ["en", "zh"])
def test_home_examples_state_literal_conditions(language):
    expected = [
        {
            "place": ("region:北部",),
            "time": ("2022", "2022"),
            "formats": ("CSV",),
        },
        {
            "place": (f"county:{63000}",),
            "time": ("2024", "2024"),
            "formats": ("CSV",),
        },
        {},
    ]
    for example, values in zip(BUILT_IN.examples, expected, strict=True):
        query = example["query"][language]
        found = {item.field: item.values for item in read_mentions(query)}
        assert found == values, query
