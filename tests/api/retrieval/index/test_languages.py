"""Check language evidence in the catalog, index and cards."""

import json
import unittest

from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.conditions import index_fields
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import classify_parts
from tests.support.dataset_fixtures import formats
from tests.support.language_fixture import language_bundle, language_report


class LanguageIndexTests(unittest.TestCase):
    def test_cards_keep_published_and_inferred_language_separate(self):
        built = language_bundle()
        self.addCleanup(built.close)
        payload = {
            "query": "水質資料",
            "top_k": 8,
            "conditions": {},
            "withdrawn": [],
        }
        found = ValidatedSearch.from_report(
            payload["query"],
            language_report(built, payload),
            conditions={},
            manifest_sha256=built.manifest_sha256,
            maximum=8,
        )
        self.assertEqual(
            [
                (None, "zho"),
                (["zho"], None),
                (["eng", "nld"], None),
                (None, None),
                (None, "eng"),
                (None, None),
                (None, None),
                (None, None),
            ],
            [
                (card.get("language"), card.get("inferred_language"))
                for card in found.cards()
            ],
        )

    def test_built_language_projection_and_api_cards(self):
        built = language_bundle()
        self.addCleanup(built.close)
        rows = built.bundle.condition_metadata
        chinese, declared, override, unknown, english, *mixed = rows
        self.assertEqual(
            ["zho", None, None, None, "eng", None, None, None],
            [row.get("inferred_language") for row in rows.values()],
        )
        self.assertEqual(
            {"zho", "eng", "nld"}, built.bundle.condition_values["language"]
        )
        for key, expected in (
            (declared, b'["zho"]'),
            (override, b'["eng","nld"]'),
        ):
            projected = index_fields.metadata(
                rows[key], built.bundle.bundle_id
            )
            self.assertEqual(
                expected,
                json.dumps(
                    projected["language"], separators=(",", ":")
                ).encode(),
            )
            self.assertIsNone(projected["inferred_language"])
        self.assertEqual([], condition_fields(rows[chinese])["language"])

        conditions = {"language": formats(["zho"], exclude=["nld"])}
        payload = {
            "query": "水質資料",
            "top_k": 8,
            "conditions": conditions,
            "withdrawn": [],
        }
        value = language_report(built, payload)
        found = ValidatedSearch.from_report(
            payload["query"],
            value,
            conditions=conditions,
            manifest_sha256=built.manifest_sha256,
            maximum=8,
        )
        self.assertEqual(
            [chinese, declared, unknown, *mixed],
            [row["dataset_id"] for row in found.rows],
        )
        for i, row in enumerate(found.cards()):
            parts = classify_parts(
                condition_fields(rows[row["dataset_id"]]), conditions
            )
            state = "match" if i < 2 else "unknown"
            self.assertEqual({"language": state}, parts)
            self.assertEqual(
                "zho" if i == 0 else None, row.get("inferred_language")
            )

        payload["conditions"] = {"language": formats(exclude=["zho"])}
        rows = language_report(built, payload)["results"]
        self.assertEqual(
            [override, unknown, english, *mixed],
            [row["dataset_id"] for row in rows],
        )
