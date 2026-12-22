"""Check that the home page's example searches state exact conditions."""

import json
import re
from datetime import date

import pytest

from search.api.conversation.civil_dates import stated_coverage_dates
from search.api.conversation.file_grounding import stated_format_edit
from search.api.conversation.places import resolve_area
from search.operations.shared.paths import repository_root

ROOT = repository_root()


@pytest.mark.parametrize("locale", ["en", "zh-tw"])
def test_home_examples_state_literal_conditions(locale):
    source = (ROOT / f"web/src/locale-{locale}.ts").read_text(encoding="utf-8")
    examples = re.search(
        r"searchExamples: \[(.*?)^\s*\],", source, re.M | re.S
    )
    assert examples is not None
    queries = re.findall(r'\bquery:\s*("(?:[^"\\]|\\.)*")', examples[1])
    expected = [("region:北部", 2022), (f"prefer:{63000}", 2024), (None, None)]
    assert len(queries) == len(expected)
    for literal, (place, year) in zip(queries, expected, strict=True):
        query = json.loads(literal)
        assert resolve_area(query) == (place, None, ()), query
        periods = [bounds for _, bounds in stated_coverage_dates(query)]
        formats = stated_format_edit(query, include_standard=True)
        if year is None:
            assert periods == [], query
            assert formats is None, query
        else:
            assert periods == [
                (date(year, 1, 1).toordinal(), date(year, 12, 31).toordinal())
            ], query
            assert formats == {"mode": "any", "values": ["CSV"]}, query
