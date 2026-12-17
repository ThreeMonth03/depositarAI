import copy
import unittest

import pytest

from search.api.retrieval.metadata import (
    card_coverage,
    card_presentation,
    validate_card_presentation,
)
from search.api.shared.catalog import catalog_display_metadata
from search.tests.sealed_catalog_fixture import SealedCatalogFixture, _record

pytestmark = [pytest.mark.integration, pytest.mark.host_search]


class CatalogPresentationTests(unittest.TestCase):
    def setUp(self):
        self.document = {
            "title": "河口資料",
            "notes": " 河口資料。 ",
            "organization_title": "資料中心",
            "metadata_modified": "2026-12-13",
            "resource_context": [{"columns": ["日期", "水位"], "excerpt": ""}],
        }
        self.metadata = {"resources": [], "remarks": "", "process_step": ""}
        self.coverage = {"start": None, "end": None, "status": "absent"}

    def presentation(self):
        return validate_card_presentation(
            card_presentation(self.document, self.metadata, self.coverage)
        )

    def test_fallback_order_and_original_description(self):
        resource = {
            "name": "測站",
            "description": "水庫集水區與河口監測的長期資料收錄與統整",
        }
        self.metadata["resources"].append(resource)
        self.metadata.update(remarks="每期經校正。", process_step="以月彙整。")
        for field, source in (
            ("remarks", "remarks"),
            ("process_step", "process_step"),
            ("description", "resource_description"),
            ("columns", "archived_extract"),
        ):
            with self.subTest(source=source):
                self.assertEqual(
                    source, self.presentation()["summary"]["source"]
                )
                if field == "description":
                    resource["description"] = resource["name"]
                elif field == "columns":
                    self.document["resource_context"][0]["columns"] = []
                else:
                    self.metadata[field] = "未提供"
        self.document["resource_context"][0]["excerpt"] = (
            "測站逐月彙整資料 " * 50 + "https://example.test/hidden"
        )
        summary = self.presentation()["summary"]["text"]
        self.assertLessEqual(len(summary), 320)
        self.assertNotIn("https", summary)
        self.assertEqual(" 河口資料。 ", self.document["notes"])
        self.document["notes"] = "發布者描述的測站資料"
        self.assertNotIn("summary", self.presentation())

    def test_duplicate_identity_preserves_edition_period_and_set(self):
        url = "https://example.test/measurements.csv"
        self.metadata["resources"] = [
            {"name": "測站 v1.2", "url": url, "description": ""}
        ]
        key = self.presentation()["duplicate_key"]
        self.document["title"] = " 河口・資料 "
        self.document["organization_title"] = "資 料 中 心"
        self.metadata["resources"] *= 2
        self.assertEqual(key, self.presentation()["duplicate_key"])
        self.metadata["resources"][0]["name"] = "測站 v12"
        self.assertNotEqual(key, self.presentation()["duplicate_key"])
        self.metadata["resources"][0]["name"] = "測站 v1.2"
        self.coverage.update(start="2024", end="2025", status="complete")
        self.assertNotEqual(key, self.presentation()["duplicate_key"])
        self.coverage.update(start=None, end=None, status="absent")
        self.metadata["resources"][0]["url"] = ""
        self.assertNotIn("duplicate_key", self.presentation())

    def test_verified_bundle_supplies_separate_years_and_all_unlinked_rows(
        self,
    ):
        raw = _record(1, "catalog-display")
        raw["notes"] = raw["title"]
        raw["remarks"] = "逐月彙整後校正。"
        raw["resources"].extend(
            [
                {
                    "id": "resource-2",
                    "name": "封存資料",
                    "file_name": "民國108年度.csv",
                    "url": "",
                    "original_url": "https://example.test/records_2021.csv",
                },
                {"id": "resource-3", "name": ""},
            ]
        )
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        document = fixture.bundle.documents[0]
        coverage = card_coverage(fixture.bundle.condition_metadata[raw["id"]])
        metadata = catalog_display_metadata(
            fixture.path, fixture.manifest_sha256
        )
        presentation = card_presentation(
            document, metadata[raw["id"]], coverage
        )
        self.assertEqual([2019, 2021], presentation["filename_years"])
        self.assertEqual(
            ["測站 CSV", "未命名資源"], presentation["missing_links"]
        )
        self.assertEqual("absent", coverage["status"])
        self.assertEqual(3, document["resource_count"])
        self.assertEqual(raw["notes"], document["notes"])
        specified = {**coverage, "start": "2020", "status": "partial"}
        self.assertNotIn(
            "filename_years",
            card_presentation(document, metadata[raw["id"]], specified),
        )

    def test_presentation_does_not_mutate_input(self):
        before = copy.deepcopy((self.document, self.metadata, self.coverage))
        self.presentation()
        self.assertEqual(before, (self.document, self.metadata, self.coverage))
