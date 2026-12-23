"""Check that the home page's example searches state exact conditions."""

import json
import re

import pytest

from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


@pytest.mark.parametrize("locale", ["en", "zh-tw"])
def test_home_examples_state_literal_conditions(locale):
    source = (ROOT / f"web/src/locale-{locale}.ts").read_text(encoding="utf-8")
    examples = re.search(
        r"searchExamples: \[(.*?)^\s*\],", source, re.M | re.S
    )
    assert examples is not None
    queries = re.findall(r'\bquery:\s*("(?:[^"\\]|\\.)*")', examples[1])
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
    assert len(queries) == len(expected)
    for literal, values in zip(queries, expected, strict=True):
        query = json.loads(literal)
        found = {item.field: item.values for item in read_mentions(query)}
        assert found == values, query
