"""Check what the reranker reads of a dataset."""

import unittest

from depositarai.api.shared.rerank_replay import passage
from depositarai.reranker.contract import MAX_PASSAGE_CHARS


class PassageTests(unittest.TestCase):
    def test_the_reranker_reads_these_fields_of_a_dataset(self):
        card = {
            "title": "title",
            "notes": "n" * 20000,
            "tags": ["tag"],
            "organization_title": "org",
            "resource_formats": ["PDF"],
            "resource_context": [],
        }
        self.assertEqual(
            passage(card),
            (
                "Title: title\n"
                "Formats: PDF\n"
                "Tags: tag\n"
                "Organization: org\n"
                "Description: " + "n" * 20000
            )[:8192],
        )

    def test_grounded_resource_content_precedes_long_metadata_notes(self):
        card = {
            "title": "title",
            "notes": "metadata " * 4000,
            "tags": ["tag"],
            "organization_title": "org",
            "resource_formats": ["CSV", "PDF"],
            "resource_context": [
                {
                    "resource_id": "00000000-0000-0000-0000-000000000001",
                    "name": "Observation table",
                    "format": "CSV",
                    "url": (
                        "https://data.depositar.io/dataset/a/resource/00000000-0000-0000-0000-000000000001"
                    ),
                    "columns": ["station", "water temperature"],
                    "excerpt": "",
                },
                {
                    "resource_id": "00000000-0000-0000-0000-000000000002",
                    "name": "Observation report",
                    "format": "PDF",
                    "url": (
                        "https://data.depositar.io/dataset/a/resource/00000000-0000-0000-0000-000000000002"
                    ),
                    "columns": [],
                    "excerpt": "Measured coastal water temperature.",
                },
            ],
        }
        text = passage(card)
        self.assertEqual(len(text), MAX_PASSAGE_CHARS)
        self.assertLess(text.index("CSV columns:"), text.index("Description:"))
        self.assertLess(text.index("PDF excerpt:"), text.index("Description:"))
        self.assertIn("station, water temperature", text)
        self.assertIn("Measured coastal water temperature.", text)
        self.assertNotIn("https://", text)
        self.assertNotIn("00000000-", text)
