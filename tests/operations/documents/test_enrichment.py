"""Keep the file texts of a sealed catalog across updates."""

import gzip
import json
import tempfile
import unittest
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai.catalog import metadata
from depositarai.catalog.build import normalize
from depositarai.catalog.build.builder import build_bundle
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.catalog.layout import RESOURCE_CONTEXT_NAME
from depositarai.operations.metadata_sync import storage
from depositarai.operations.metadata_sync import sync as metadata_sync
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from tests.support.ckan import dataset, keyset_page
from tests.support.enrichment import with_provenance

DATASET = "00000000-0000-4000-8000-000000000001"
RESOURCE = "11111111-1111-4111-8111-111111111111"
# Another cleaning pass would decode the entity.
TEXT = "A &amp; B"


class ResourceEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.root / "cache"
        self.cache.mkdir(mode=0o700)
        self.sealed = self.root / "sealed"
        self.sealed.mkdir(mode=0o700)
        self.rows = [
            dataset(
                id=DATASET,
                name="water",
                title="Water observations",
                resources=[
                    {
                        "id": RESOURCE,
                        "name": "Water samples",
                        "format": "CSV",
                        "url": "https://data.depositar.io/water.csv",
                        "size": 26,
                        "last_modified": "2026-01-01T00:00:00",
                    }
                ],
            )
        ]
        self.fetches = 0

    def fetch(self, after_id: str | None, size: int, _deadline: float):
        self.fetches += 1
        return keyset_page(self.rows, after_id, size)

    def sync(self, **options: Any):
        return metadata_sync.sync(self.cache, fetch=self.fetch, **options)

    def sealed_baseline(self, text: str = TEXT, *, truncated=False, **reading):
        """Build a catalog with the text that an earlier night has read."""
        report = self.sync()
        file = self.rows[0]["resources"][0]
        csv = file["format"] == "CSV"
        layout = {}
        if reading:
            layout = {"csv_layout": {**reading, "positions": [1]}}
        entry = with_provenance(
            {
                "resource_id": RESOURCE,
                "name": "Water samples",
                "format": file["format"],
                "url": "https://data.depositar.io/dataset/water/resource/"
                + RESOURCE,
                "columns": [text] if csv else [],
                "excerpt": "" if csv else text[:320],
                **layout,
            },
            index_text=text,
            truncated=truncated,
        )
        if reading:
            digest = entry["content_sha256"]
            entry["csv_read"] = {**reading, "input_sha256": digest}
        return build_bundle(
            Path(report["snapshot_path"]),
            self.sealed,
            resource_context={DATASET: [entry]},
            resource_context_is_sealed=True,
        )

    def carry(self, baseline: Mapping[str, Any]):
        return self.sync(
            baseline=(baseline["bundle_path"], baseline["manifest_sha256"]),
            selection=ProfileSelection(carry_profiles=True),
        )

    def sealed_text(self, report: Mapping[str, Any]):
        path = Path(report["bundle_path"])
        bundle = CatalogBundle.load(
            path, expected_manifest_sha256=report["manifest_sha256"]
        )
        with gzip.open(path / RESOURCE_CONTEXT_NAME, "rt") as artifact:
            (entry,) = json.loads(artifact.readline())["resources"]
        return bundle.documents[0], entry

    def assert_carry_counts(
        self,
        report: Mapping[str, Any],
        carried: int,
        discarded: int,
    ):
        self.assertEqual(
            {
                "carried_count": carried,
                "discarded_count": discarded,
            },
            report["resource_profiles"],
        )

    def test_unchanged_file_keeps_its_text_and_document_digest(self):
        for file_format in ("CSV", "PDF"):
            with self.subTest(file_format):
                self.rows[0]["resources"][0]["format"] = file_format
                baseline = self.sealed_baseline()
                original, original_entry = self.sealed_text(baseline)
                self.assertEqual(TEXT, original_entry["index_text"])

                carried = self.carry(baseline)
                document, entry = self.sealed_text(carried)
                self.assertEqual(original_entry, entry)
                self.assertEqual(
                    original["depositar_document_sha256"],
                    document["depositar_document_sha256"],
                )
                self.assertEqual("no_search_change", carried["diff"]["status"])
                self.assert_carry_counts(carried, 1, 0)

    def test_a_renamed_dataset_and_file_keep_the_text(self):
        carried = self.carry(self.sealed_baseline())
        _, original = self.sealed_text(carried)
        # The address is that of the new record, even if the text is older.
        self.rows[0]["name"] = "water-renamed"
        self.rows[0]["resources"][0]["name"] = "Water &amp; samples"
        renamed = self.carry(carried)
        self.assert_carry_counts(renamed, 1, 0)
        _, entry = self.sealed_text(renamed)
        expected = deepcopy(original)
        expected["context"].update(
            url="https://data.depositar.io/dataset/water-renamed/resource/"
            + RESOURCE,
            name="Water & samples",
        )
        self.assertEqual(expected, entry)

    def test_the_layout_of_a_table_stays_with_its_text(self):
        baseline = self.sealed_baseline(
            encoding="utf-8",
            separator=None,
            header_line=1,
            column_count=1,
            certain=False,
        )
        _, original = self.sealed_text(baseline)
        document, entry = self.sealed_text(self.carry(baseline))
        self.assertEqual(original, entry)
        self.assertEqual(
            entry["content_sha256"], entry["csv_read"]["input_sha256"]
        )
        layout = document["resource_context"][0]["csv_layout"]
        self.assertEqual((1,), layout["positions"])
        self.assertNotIn("input_sha256", layout)

    def test_renamed_file_combines_the_truncation_of_text_and_name(self):
        resource = self.rows[0]["resources"][0]
        bounded_name = "水" * 160
        for original_truncated, suffix, expected_truncated in (
            (False, "", False),
            (False, "樣", True),
            (True, "", True),
            (True, "樣", True),
        ):
            with self.subTest(
                original_truncated=original_truncated, suffix=suffix
            ):
                resource["name"] = "Water samples"
                baseline = self.sealed_baseline(truncated=original_truncated)
                resource["name"] = bounded_name + suffix
                _, entry = self.sealed_text(self.carry(baseline))
                name = entry["context"]["name"]
                self.assertEqual(160, len(name))
                self.assertNotIn("樣", name)
                self.assertIs(entry["truncated"], expected_truncated)

    def test_changed_or_incomplete_file_loses_its_text(self):
        baseline = self.sealed_baseline()
        resource = self.rows[0]["resources"][0].copy()
        for field, value in (
            ("url", "https://data.depositar.io/new-water.csv"),
            ("size", 27),
            ("size", None),
            ("last_modified", ""),
            ("last_modified", "2026-02-01T00:00:00"),
            ("format", "PDF"),
            ("hash", "different"),
            ("metadata_modified", "2026-02-01T00:00:00"),
            ("id", "22222222-2222-4222-8222-222222222222"),
        ):
            with self.subTest(field=field, value=value):
                self.rows[0]["resources"] = [{**resource, field: value}]
                carried = self.carry(baseline)
                self.assert_carry_counts(carried, 0, 1)
                self.assertIn(
                    "resource_context", carried["diff"]["changed"][0]["fields"]
                )

    def test_removed_file_loses_its_text(self):
        baseline = self.sealed_baseline()
        self.rows[0]["resources"][0]["state"] = "deleted"
        # With no texts left, the metadata build is already complete.
        with patch.object(
            storage.builder, "build_bundle", wraps=build_bundle
        ) as build:
            self.assert_carry_counts(self.carry(baseline), 0, 1)
        build.assert_called_once()

    def test_a_withdrawn_dataset_takes_its_text_along(self):
        other = "00000000-0000-4000-8000-000000000002"
        self.rows.append(dataset(id=other, name="air"))
        baseline = self.sealed_baseline()
        del self.rows[0]
        self.assert_carry_counts(self.carry(baseline), 0, 1)

    def test_unchanged_file_survives_a_change_to_its_neighbour(self):
        files = self.rows[0]["resources"]
        files.append({**files[0], "id": DATASET, "name": "Other"})
        baseline = self.sealed_baseline()
        files[1]["hash"] = "revised"
        carried = self.carry(baseline)
        self.assert_carry_counts(carried, 1, 0)
        self.assertEqual(
            self.sealed_text(baseline)[1], self.sealed_text(carried)[1]
        )

    def test_a_text_without_the_size_of_its_file_is_not_carried(self):
        self.rows[0]["resources"][0].pop("size")
        self.assert_carry_counts(self.carry(self.sealed_baseline()), 0, 1)

    def test_carry_requires_two_valid_equal_file_modification_times(self):
        valid = "2026-01-01T00:00:00.125Z"
        invalid_offset = "2026-01-01T00:00:00+00:99"
        resource = self.rows[0]["resources"][0]
        for before, after, expected in (
            (valid, valid, (1, 0)),
            (valid, "2026-01-01T00:00:00.125+00:00", (0, 1)),
            (valid, "unknown", (0, 1)),
            ("unknown", valid, (0, 1)),
            ("unknown", "unknown", (0, 1)),
            ("2026-02-30T12:00:00", "2026-02-30T12:00:00", (0, 1)),
            (invalid_offset, invalid_offset, (0, 1)),
            ("2026-01-01", "2026-01-01", (0, 1)),
            (None, None, (0, 1)),
        ):
            with self.subTest(before=before, after=after):
                resource["last_modified"] = before
                baseline = self.sealed_baseline()
                resource["last_modified"] = after
                self.assert_carry_counts(self.carry(baseline), *expected)

    def replace_texts(self, baseline: Mapping[str, Any], *, header=False):
        artifact = Path(baseline["bundle_path"]) / RESOURCE_CONTEXT_NAME
        if header:
            # Another time in the header, with the same length and texts.
            data = bytearray(artifact.read_bytes())
            data[4] ^= 1
        else:
            raw = gzip.decompress(artifact.read_bytes())
            self.assertIn(TEXT.encode(), raw)
            data = gzip.compress(raw.replace(TEXT.encode(), b"tampered!"))
        artifact.chmod(0o600)
        artifact.write_bytes(data)
        artifact.chmod(0o400)

    def test_changed_texts_are_refused_before_the_download(self):
        baseline = self.sealed_baseline()
        self.replace_texts(baseline)
        previous = (self.cache / "latest.json").read_bytes()
        fetches = self.fetches
        with self.assertRaises(BundleError):
            self.carry(baseline)
        self.assertEqual(fetches, self.fetches)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_texts_are_checked_again_after_the_download(self):
        baseline = self.sealed_baseline()
        previous = (self.cache / "latest.json").read_bytes()
        fetches = self.fetches
        original_fetch = self.fetch

        def fetch(*args: Any):
            if self.fetches == fetches:
                self.replace_texts(baseline, header=True)
            return original_fetch(*args)

        with (
            patch.object(self, "fetch", side_effect=fetch),
            self.assertRaisesRegex(storage.SyncError, "catalog changed"),
        ):
            self.carry(baseline)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_a_text_with_old_spaces_is_repaired_once(self):
        self.rows[0]["resources"][0]["format"] = "PDF"
        text = "서울 大氣 데이터 " + "水 " * 308 + "澎 湖 縣 ,資料 PDF 2023 年"
        with (
            patch.object(metadata, "join_cjk_file_text", side_effect=str),
            patch.object(normalize, "join_cjk_file_text", side_effect=str),
        ):
            old = self.sealed_baseline(text)
        old_document, old_entry = self.sealed_text(old)
        self.assertIn("澎 湖 縣", old_entry["index_text"])

        rebuilt = self.carry(old)
        document, entry = self.sealed_text(rebuilt)
        text = "서울 大氣 데이터 " + "水" * 308 + "澎湖縣 ,資料 PDF 2023 年"
        self.assertEqual(text, entry["index_text"])
        self.assertEqual(text[:320], entry["context"]["excerpt"])
        self.assertIn(text, document["content"])
        self.assertNotEqual(
            old_document["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )
        self.assertEqual(
            (document, entry), self.sealed_text(self.carry(rebuilt))
        )
