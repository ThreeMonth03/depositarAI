"""Private profile checks and their public resource cards."""

import unittest
from copy import deepcopy
from typing import Any

from depositarai.catalog import provenance, resources


class ProvenanceTests(unittest.TestCase):
    def entry(self) -> dict[str, Any]:
        identifier = "11111111-1111-4111-8111-111111111111"
        context = {
            "resource_id": identifier,
            "name": "Water observations",
            "format": "CSV",
            "url": resources.resource_url(
                resources.canonical_dataset_url("water"),
                identifier,
            ),
            "columns": ["pH", "eventDate"],
            "excerpt": "",
        }
        return {
            "context": context,
            "index_text": " ".join(context["columns"]),
            "profile_sha256": "a" * 64,
            "source_manifest_sha256": "b" * 64,
            "content_sha256": "c" * 64,
            "extractor_image_id": "sha256:" + "d" * 64,
            "extractor_source_sha256": "e" * 64,
            "acquired_at": 1,
            "truncated": False,
        }

    def test_independent_mutable_copies(self):
        original = [self.entry()]
        copied = provenance.validate_enrichment_resources(original)
        copied[0]["context"]["columns"].append("extra")
        self.assertEqual(
            ["pH", "eventDate"], original[0]["context"]["columns"]
        )

    def test_private_provenance_types_and_public_text_agreement(self):
        original = self.entry()
        for changes in (
            {"acquired_at": True},
            {"truncated": 1},
            {"profile_sha256": "a" * 63},
            {"extractor_image_id": "tag:latest"},
            {"index_text": "unrelated values"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                provenance.validate_enrichment_resources(
                    [{**original, **changes}]
                )
        pdf = deepcopy(original)
        pdf["context"].update(format="PDF", columns=[], excerpt="wrong")
        with self.assertRaises(ValueError):
            provenance.validate_enrichment_resources([pdf])
