"""Validate format groups, facets and the conditions attached to cards."""

import copy
import unittest
from pathlib import Path

from pydantic import ValidationError

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import (
    Conditions,
    RetrievalRequest,
    RetrievalResponse,
)
from depositarai.api.shared.config import Settings
from tests.api.retrieval.fixtures.ranking import CSV
from tests.support.dataset_fixtures import RetrievalFixture
from tests.support.web_support import plain_search


class ConditionSchemaTests(unittest.IsolatedAsyncioTestCase):
    def test_malformed_format_groups_are_validation_errors(self):
        for value in (
            {"mode": "all", "include": None, "exclude": []},
            {"mode": "all", "include": 3, "exclude": []},
            {"mode": "all", "include": True, "exclude": []},
            {"mode": "bogus", "include": ["CSV"], "exclude": []},
            {"mode": "any", "include": [], "exclude": []},
            {"mode": "any", "include": ["CSV"], "exclude": ["CSV"]},
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                Conditions.model_validate({"formats": value})
        single = Conditions.model_validate(
            {"formats": {"mode": "all", "include": ["CSV"], "exclude": []}}
        )
        self.assertEqual(single.formats.mode, "any")

    def test_zero_count_facets_and_alternatives_use_both_sides(self):
        group = {"include": ["bay"], "exclude": ["hill"]}
        reply = plain_search().model_dump()
        reply["applied_conditions"] = {"publisher": group}
        reply["facets"] = {"publisher": [{"selected": 1, "count": 0}]}
        reply["alternatives"] = {"publisher": ["city"]}
        parsed = RetrievalResponse.model_validate(reply)
        self.assertEqual(parsed.facets["publisher"][0].value, "hill")

        for label in ("bay", "hill"):
            with self.subTest(label=label):
                reply["facets"] = {"publisher": [{"value": label, "count": 0}]}
                RetrievalResponse.model_validate(reply)
                reply["facets"] = {}
                reply["alternatives"] = {"publisher": [label]}
                with self.assertRaisesRegex(
                    ValidationError, "invalid catalog alternatives"
                ):
                    RetrievalResponse.model_validate(reply)
                reply["alternatives"] = {"publisher": ["city"]}

    async def test_cards_name_exactly_the_applied_conditions(self):
        engine = RetrievalEngine(
            RetrievalFixture(),
            Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"), True),
        )
        result = await engine.search(
            RetrievalRequest(query="氣候", conditions=CSV), "test"
        )
        RetrievalResponse.model_validate(result)
        plain = await engine.search(RetrievalRequest(query="氣候"), "test")
        RetrievalResponse.model_validate(plain)
        for source, change in (
            (result, {"condition_parts": {}}),
            (result, {"condition_parts": {"time": "match"}}),
            (
                result,
                {"condition_parts": {"time": "match", "formats": "match"}},
            ),
            (
                result,
                {"condition_status": "not_checked", "condition_parts": {}},
            ),
            (
                plain,
                {"condition_status": "match", "condition_parts": {}},
            ),
            (
                plain,
                {
                    "condition_status": "match",
                    "condition_parts": {"formats": "match"},
                },
            ),
        ):
            with self.subTest(change=change):
                tampered = copy.deepcopy(source)
                tampered["cards"][0].update(change)
                with self.assertRaises(ValidationError):
                    RetrievalResponse.model_validate(tampered)
