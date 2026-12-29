"""Check which subjects can start an ordinary search."""

import pytest

from tests.quality.fixtures import SearchFixture, turn


class SearchQualityTests:
    # Keep the unittest class name while pytest supplies individual cases.
    __test__ = True

    @pytest.mark.parametrize(
        "fields",
        [{"topic": None}, {"topic": ""}, {"browse": 1}],
        ids=["missing", "empty", "non_boolean_browse"],
    )
    def test_a_search_needs_a_subject_or_an_explicit_browse_flag(self, fields):
        value = turn(None)
        value["response"]["result"]["state"].update(fields)
        issues = SearchFixture().check(value)["issues"]
        assert "topic_missing" in issues
