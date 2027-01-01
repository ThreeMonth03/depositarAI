import copy
from unittest.mock import patch

from depositarai.api.retrieval import (
    card_presentation as presentation_metadata,
)
from depositarai.api.retrieval.card_fields import (
    card_coverage,
)
from depositarai.api.retrieval.card_presentation import card_presentation
from depositarai.api.retrieval.results import catalog_card
from depositarai.api.shared.catalog import catalog_display_metadata
from depositarai.catalog.metadata import STRING_LIMITS
from tests.api.retrieval.fixtures.presentation import CardPresentationFixture
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


class CardPresentationTests(CardPresentationFixture):
    def test_a_full_card_keeps_the_first_file_description(self):
        self.metadata["resources"] = [
            {"name": "2021.csv", "description": "河口逐日鹽度"},
            {"name": "2022.csv", "description": "河口逐日水溫"},
        ]
        both = self.presentation()
        self.assertEqual(2, len(both["file_descriptions"]))
        with patch.object(
            presentation_metadata,
            "MAX_CARD_PRESENTATION_BYTES",
            presentation_metadata.card_presentation_bytes(both) - 1,
        ):
            [first] = self.presentation()["file_descriptions"]
        self.assertEqual("河口逐日鹽度", first["text"])

    def test_short_description_and_filename_year_are_separate(self):
        self.metadata["resources"] = [
            {"name": "2021.csv", "description": "河口逐日鹽度"},
            {"name": "2022.csv", "description": "2022.csv"},
        ]
        result = self.presentation()
        self.assertEqual(
            [{"name": "2021.csv", "text": "河口逐日鹽度"}],
            result["file_descriptions"],
        )
        self.assertEqual([2021, 2022], result["filename_years"])
        self.assertEqual("absent", self.coverage["status"])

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

    def test_duplicate_identity_uses_organization_id(self):
        self.metadata["resources"] = [
            {
                "name": "測站",
                "url": "https://example.test/measurements.csv",
                "description": "",
            }
        ]
        key = self.presentation()["duplicate_key"]
        self.document["organization_id"] = "organization-b"
        self.assertNotEqual(key, self.presentation()["duplicate_key"])
        self.document.update(
            organization_id="organization-a", organization_title="新資料中心"
        )
        self.assertEqual(key, self.presentation()["duplicate_key"])
        self.document["organization_id"] = ""
        self.assertNotIn("duplicate_key", self.presentation())

    def test_duplicate_identity_uses_calendar_and_edition_names(self):
        self.metadata["resources"] = [
            {
                "name": "測站",
                "url": "https://example.test/file",
                "description": "",
            }
        ]
        key = self.presentation()["duplicate_key"]
        for name, changes_key in (
            ("測站 2.5", False),
            ("測站第 2.5版", True),
            ("測站版次： 2.5", True),
            ("測站2021.csv", True),
        ):
            with self.subTest(name=name):
                self.metadata["resources"][0]["name"] = name
                self.assertEqual(
                    changes_key, key != self.presentation()["duplicate_key"]
                )
        self.metadata["resources"][0]["name"] = "測站 3.2三期"
        key = self.presentation()["duplicate_key"]
        self.metadata["resources"][0]["name"] = "測站 2三期"
        self.assertEqual(key, self.presentation()["duplicate_key"])

    def test_duplicate_identity_keeps_unicode_comparison_digest(self):
        digest = (
            "bde8b60772d5461e2105c94f842e172751dddbc4c858649ea86f4b585bb85614"
        )
        self.document.update(
            title="Ａ－Straße・河口 İ℉", organization_title="資料．中心"
        )
        self.metadata["resources"] = [
            {"name": "測站", "url": "https://example.test/measurements.csv"}
        ]
        self.assertEqual(self.presentation()["duplicate_key"], digest)
        self.document.update(
            title=" A STRASSE 河口 IF ", organization_title="資料中心"
        )
        self.assertEqual(self.presentation()["duplicate_key"], digest)
        self.document["title"] = "！？"
        self.assertNotIn("duplicate_key", self.presentation())

    def test_verified_bundle_supplies_separate_years_and_all_unlinked_rows(
        self,
    ):
        raw = _record(1, "catalog-display")
        raw["notes"] = raw["title"]
        raw["remarks"] = "逐月彙整後校正。"
        raw["edition"] = 2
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
        self.assertEqual(metadata[raw["id"]]["edition"], (2,))
        presentation = card_presentation(
            document, metadata[raw["id"]], coverage
        )
        self.assertEqual([2019, 2021], presentation["filename_years"])
        self.assertEqual(["測站 CSV", ""], presentation["missing_links"])
        self.assertEqual("absent", coverage["status"])
        self.assertEqual(3, document["resource_count"])
        self.assertEqual(raw["notes"], document["notes"])
        self.assertEqual(
            raw["organization"]["id"], document["organization_id"]
        )
        specified = {**coverage, "start": "2020", "status": "partial"}
        self.assertNotIn(
            "filename_years",
            card_presentation(document, metadata[raw["id"]], specified),
        )

    def test_idless_files_keep_their_own_links_after_cleaning_and_sorting(
        self,
    ):
        raw = _record(1, "catalog-display")
        raw["resources"] = [
            {"name": "B"},
            {"name": " Ａ ", "original_url": "https://example.test/2021.csv"},
            {"name": "A", "edition": 2},
            {"name": "A", "edition": 3},
        ]
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        metadata = catalog_display_metadata(
            fixture.path, fixture.manifest_sha256
        )[raw["id"]]
        presentation = card_presentation(
            fixture.bundle.documents[0], metadata, self.coverage
        )
        self.assertEqual([2021], presentation["filename_years"])
        self.assertEqual(["A", "A", "B"], presentation["missing_links"])
        self.assertEqual(
            [(), (2,), (3,), ()],
            [row["edition"] for row in metadata["resources"]],
        )

    def test_file_access_and_card_agree_on_links_in_a_sealed_bundle(self):
        for fields, access in (
            ({"original_url": "https://example.org/data"}, "available"),
            ({"url": "https://example.org/login?next=/data.csv"}, "none"),
            ({"url": "https://example.org/project/index.html"}, "none"),
            ({"cache_url": "https://example.org/sign-in/"}, "none"),
            ({"ckan_url": "https://example.org/user/login"}, "none"),
            ({"original_url": "https://example.org/info.htm"}, "none"),
            ({"url": "https://example.org/login/data.csv"}, "available"),
            (
                {
                    "url": "https://example.org/login",
                    "cache_url": "https://example.org/data.csv",
                },
                "available",
            ),
            ({"url": "a.csv"}, "none"),
            ({"url": "https://"}, "none"),
            ({"url": "https://youtu.be/clip"}, "none"),
            ({"cache_url": "https://example.org/data".ljust(2049)}, "none"),
        ):
            with self.subTest(fields=fields):
                raw = _record(1, "catalog-display")
                raw["resources"][0].update(fields)
                fixture = SealedCatalogFixture([raw])
                self.addCleanup(fixture.close)
                row = fixture.bundle.condition_metadata[raw["id"]]
                display = catalog_display_metadata(
                    fixture.path, fixture.manifest_sha256
                )
                card = card_presentation(
                    fixture.bundle.documents[0],
                    display[raw["id"]],
                    card_coverage(row),
                )
                self.assertEqual("missing_links" in card, access == "none")
                self.assertEqual(row["inferred_file_access"], access)
                result = catalog_card(fixture.bundle.documents[0], row, 1)
                self.assertEqual(result["file_access"], access)
                row = dict(row)
                del row["inferred_file_access"]
                old = catalog_card(fixture.bundle.documents[0], row, 1)
                self.assertNotIn("file_access", old)

    def test_verified_bundle_bounds_raw_display_fields(self):
        raw = _record(1, "catalog-display")
        raw["resources"].append(
            {
                "id": "resource-2",
                "name": "歷年資料",
                "file_name": "民國108年度.csv".ljust(
                    STRING_LIMITS["resource_name"] + 1, "x"
                ),
                "url": "",
                "original_url": "https://example.test/2021/".ljust(
                    STRING_LIMITS["resource_url"] + 1, "x"
                ),
                "ckan_url": "https://example.test/records_2022.csv",
                "edition": "x" * (STRING_LIMITS["list_item"] + 1),
            }
        )
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        document = fixture.bundle.documents[0]
        coverage = card_coverage(fixture.bundle.condition_metadata[raw["id"]])
        metadata = catalog_display_metadata(
            fixture.path, fixture.manifest_sha256
        )
        display = metadata[raw["id"]]
        row = display["resources"][1]
        self.assertIsNone(row["file_name"])
        self.assertIsNone(row["alternate_urls"][0])
        self.assertEqual((), row["edition"])
        with patch.object(
            presentation_metadata,
            "_filename_years",
            wraps=presentation_metadata._filename_years,
        ) as filename_years:
            presentation = card_presentation(document, display, coverage)
        filename_years.assert_called_once_with(
            ["測站 CSV", "歷年資料", "records_2022.csv"],
            document["metadata_modified"],
            (),
        )
        self.assertEqual([2022], presentation["filename_years"])

    def test_presentation_does_not_mutate_input(self):
        before = copy.deepcopy((self.document, self.metadata, self.coverage))
        self.presentation()
        self.assertEqual(before, (self.document, self.metadata, self.coverage))
