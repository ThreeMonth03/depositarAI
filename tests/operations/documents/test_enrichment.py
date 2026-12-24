"""Keep the texts of files from one catalog to the next one."""

import gzip
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.catalog import metadata
from depositarai.catalog.build import normalize
from depositarai.catalog.bundle import RESOURCE_CONTEXT_NAME, CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.operations.documents import new_files
from depositarai.operations.metadata_sync import sync as metadata_sync
from tests.metadata_sync.fixtures import keyset_page

DATASET = "00000000-0000-4000-8000-000000000001"
RESOURCE = "11111111-1111-4111-8111-111111111111"


class CarriedTextTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cache = self.root / "cache"
        self.cache.mkdir(mode=0o700)
        self.rows = [
            {
                "id": DATASET,
                "name": "water",
                "title": "Water observations",
                "private": False,
                "state": "active",
                "type": "dataset",
                "resources": [
                    {
                        "id": RESOURCE,
                        "name": "Water samples",
                        "format": "CSV",
                        "url": "https://data.depositar.io/water.csv",
                        "size": 26,
                        "last_modified": "2026-01-01T00:00:00",
                    }
                ],
            }
        ]
        self.fetches = 0

    def fetch(self, after_id, size, _deadline):
        self.fetches += 1
        return keyset_page(self.rows, after_id, size)

    def sync(self, **options):
        return metadata_sync.sync(self.cache, fetch=self.fetch, **options)

    def read(self, **report):
        """Build a catalog with the text of the file, as in the first night."""
        [resource] = self.rows[0]["resources"]
        pdf = resource["format"] == "PDF"
        raw = b"uniqueColumn42\nsecretValue\n"
        report = {
            "schema_version": 1,
            "status": "ok",
            "detected_mime": "application/pdf" if pdf else "text/csv",
            "input_sha256": hashlib.sha256(raw).hexdigest(),
            "columns": [] if pdf else ["uniqueColumn42"],
            "text": "uniqueColumn42\nsecretValue",
            "text_truncated": False,
            "rows_observed": None if pdf else 1,
            "rows_complete": False,
            "may_require_ocr": False,
            **report,
        }
        image = "sha256:" + "a" * 64
        reader = SimpleNamespace(image=image, read=lambda *_: report)

        def read_files(_routed, built, texts, _deadline):
            dataset_url = "https://data.depositar.io/dataset/water"
            manifest = built["manifest_sha256"]
            _, text = new_files._entry(
                reader, raw, resource, dataset_url, manifest
            )
            texts[DATASET] = [text]
            return {}

        return self.carry(self.sync(), read_files=read_files)

    def carry(self, baseline, **options):
        return self.sync(
            baseline=(baseline["bundle_path"], baseline["manifest_sha256"]),
            carry_profiles=True,
            **options,
        )

    def test_unchanged_resource_keeps_sealed_profile_and_document_digest(self):
        # One pass of the cleaning leaves an HTML entity in the column, which
        # another pass would decode.
        baseline = self.read(columns=["A &amp;amp;amp; B"])
        original, original_entry = self.sealed_profile(baseline)
        self.assertEqual(["A &amp; B"], original_entry["context"]["columns"])
        self.assertEqual("A &amp; B", original_entry["index_text"])

        carried = self.carry(baseline)
        document, entry = self.sealed_profile(carried)
        self.assertEqual(original_entry, entry)
        self.assertEqual(
            original["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )
        self.assertEqual("no_search_change", carried["diff"]["status"])
        self.assert_carry_counts(carried, 1, 0, 0)

        # The landing URL belongs to the candidate even when extraction
        # provenance belongs to an earlier snapshot.
        self.rows[0]["name"] = "water-renamed"
        self.rows[0]["resources"][0]["name"] = "Water &amp; samples"
        renamed = self.carry(carried)
        self.assert_carry_counts(renamed, 1, 0, 0)
        _, entry = self.sealed_profile(renamed)
        expected = deepcopy(original_entry)
        expected["context"].update(
            url=f"https://data.depositar.io/dataset/water-renamed/resource/"
            f"{RESOURCE}",
            name="Water & samples",
        )
        self.assertEqual(expected, entry)

    def test_renamed_resource_combines_profile_and_name_truncation(self):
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
                baseline = self.read(text_truncated=original_truncated)
                _, original = self.sealed_profile(baseline)
                self.assertIs(original["truncated"], original_truncated)

                resource["name"] = bounded_name + suffix
                _, entry = self.sealed_profile(self.carry(baseline))
                name = entry["context"]["name"]
                self.assertEqual(160, len(name))
                self.assertNotIn("樣", name)
                self.assertIs(entry["truncated"], expected_truncated)

    def test_unchanged_pdf_keeps_sealed_excerpt_and_index_text(self):
        self.rows[0]["resources"][0]["format"] = "PDF"
        baseline = self.read(text="A &amp;amp;amp; B")
        original, original_entry = self.sealed_profile(baseline)
        self.assertEqual("A &amp; B", original_entry["context"]["excerpt"])
        self.assertEqual("A &amp; B", original_entry["index_text"])

        document, entry = self.sealed_profile(self.carry(baseline))
        self.assertEqual(original_entry, entry)
        self.assertEqual(
            original["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )

    def sealed_profile(self, report):
        path = Path(report["bundle_path"])
        bundle = CatalogBundle.load(
            path, expected_manifest_sha256=report["manifest_sha256"]
        )
        with gzip.open(path / RESOURCE_CONTEXT_NAME, "rt") as artifact:
            entry = json.loads(artifact.readline())["resources"][0]
        return bundle.documents[0], entry

    def assert_carry_counts(self, report, carried, missing, discarded):
        counts = report["resource_profiles"]
        self.assertEqual(
            (carried, missing, discarded),
            tuple(
                counts[key]
                for key in (
                    "carried_count",
                    "missing_count",
                    "discarded_count",
                )
            ),
        )

    def test_changed_or_incomplete_resource_leaves_profile_out(self):
        baseline = self.read()
        resource = self.rows[0]["resources"][0].copy()
        for field, value in (
            ("url", "https://data.depositar.io/new-water.csv"),
            ("size", 27),
            ("size", None),
            ("last_modified", ""),
            ("last_modified", "2026-02-01T00:00:00"),
            ("format", "PDF"),
            ("hash", "different"),
            ("id", "22222222-2222-4222-8222-222222222222"),
        ):
            with self.subTest(field=field, value=value):
                self.rows[0]["resources"] = [{**resource, field: value}]
                carried = self.carry(baseline)
                self.assert_carry_counts(carried, 0, 1, 1)
                self.assertIn(
                    "resource_context", carried["diff"]["changed"][0]["fields"]
                )

    def test_profile_without_size_on_both_snapshots_is_not_carried(self):
        self.rows[0]["resources"][0].pop("size")
        self.assert_carry_counts(self.carry(self.read()), 0, 1, 1)

    def test_carry_requires_two_valid_equal_file_modification_times(self):
        valid = "2026-01-01T00:00:00.125Z"
        invalid_offset = "2026-01-01T00:00:00+00:99"
        resource = self.rows[0]["resources"][0]
        for before, after, expected in (
            (valid, valid, (1, 0, 0)),
            (valid, "2026-01-01T00:00:00.125+00:00", (0, 1, 1)),
            (valid, "unknown", (0, 1, 1)),
            ("unknown", valid, (0, 1, 1)),
            ("unknown", "unknown", (0, 1, 1)),
            ("2026-02-30T12:00:00", "2026-02-30T12:00:00", (0, 1, 1)),
            (invalid_offset, invalid_offset, (0, 1, 1)),
            ("2026-01-01", "2026-01-01", (0, 1, 1)),
            (None, None, (0, 1, 1)),
        ):
            with self.subTest(before=before, after=after):
                resource["last_modified"] = before
                baseline = self.read()
                resource["last_modified"] = after
                self.assert_carry_counts(self.carry(baseline), *expected)

    def tamper_sealed_profile(self, baseline):
        artifact = Path(baseline["bundle_path"]) / RESOURCE_CONTEXT_NAME
        with gzip.open(artifact, "rb") as stream:
            data = stream.read()
        self.assertIn(b"uniqueColumn42", data)
        artifact.chmod(0o600)
        artifact.write_bytes(
            gzip.compress(data.replace(b"uniqueColumn42", b"tamperedText42"))
        )
        artifact.chmod(0o400)

    def test_tampered_sealed_profile_is_rejected_before_fetch(self):
        baseline = self.read()
        self.tamper_sealed_profile(baseline)
        previous = (self.cache / "latest.json").read_bytes()
        fetches = self.fetches
        with self.assertRaises(BundleError):
            self.carry(baseline)
        self.assertEqual(fetches, self.fetches)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_profile_bytes_are_rechecked_after_the_source_scan(self):
        baseline = self.read()
        previous = (self.cache / "latest.json").read_bytes()
        fetches = self.fetches
        original_fetch = self.fetch

        def fetch(*args):
            if self.fetches == fetches:
                self.tamper_sealed_profile(baseline)
            return original_fetch(*args)

        with (
            patch.object(self, "fetch", side_effect=fetch),
            self.assertRaisesRegex(ValueError, "catalog have changed"),
        ):
            self.carry(baseline)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_carry_forward_repairs_a_legacy_sealed_pdf_profile(self):
        self.rows[0]["resources"][0]["format"] = "PDF"
        with (
            patch.object(metadata, "join_cjk_file_text", side_effect=str),
            patch.object(normalize, "join_cjk_file_text", side_effect=str),
        ):
            legacy = self.read(
                text="서울 大氣 데이터 "
                + "水 " * 308
                + "澎 \t\n湖\u3000縣 ，資料 PDF 2023 年"
            )
        old_document, old_entry = self.sealed_profile(legacy)
        self.assertIn("澎 湖 縣", old_entry["index_text"])

        rebuilt = self.carry(legacy)
        document, entry = self.sealed_profile(rebuilt)
        text = "서울 大氣 데이터 " + "水" * 308 + "澎湖縣 ,資料 PDF 2023 年"
        self.assertEqual(text, entry["index_text"])
        self.assertEqual(text[:320], entry["context"]["excerpt"])
        self.assertEqual(old_entry["profile_sha256"], entry["profile_sha256"])
        self.assertIn(text, document["content"])
        self.assertNotEqual(
            old_document["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )
        self.assertEqual(
            (document, entry), self.sealed_profile(self.carry(rebuilt))
        )

    def test_column_budget_redaction_and_truncation_are_bound_to_the_index(
        self,
    ):
        columns = ["abc@example.test"] + ["x" * 128] * 31 + ["last"]
        _, entry = self.sealed_profile(self.read(columns=columns, text="rows"))
        self.assertNotIn("@", json.dumps(entry["context"]))
        self.assertLessEqual(sum(map(len, entry["context"]["columns"])), 2048)
        self.assertTrue(entry["truncated"])
        self.assertEqual(
            " ".join(entry["context"]["columns"]), entry["index_text"]
        )
        self.assertNotIn("rows", json.dumps(entry))

    def test_pdf_excerpt_is_bounded_and_grounded_in_normalized_index_text(
        self,
    ):
        self.rows[0]["resources"][0]["format"] = "PDF"
        text = "<p>Water pdfToken42</p> " + "description " * 800
        _, entry = self.sealed_profile(self.read(text=text))
        self.assertEqual([], entry["context"]["columns"])
        self.assertEqual(
            entry["index_text"][:320], entry["context"]["excerpt"]
        )
        self.assertNotIn("<p>", entry["index_text"])

    def test_control_joined_text_passes_the_strict_public_contract(self):
        text = "A" * 320 + "e\u200b\u0301"
        for file_format, columns, expected, excerpt in (
            ("PDF", [], "A" * 320 + "é", "A" * 320),
            ("CSV", ["e\u200b\u0301"], "é", ""),
        ):
            with self.subTest(file_format=file_format):
                self.rows[0]["resources"][0]["format"] = file_format
                report = self.read(columns=columns, text=text)
                _, entry = self.sealed_profile(report)
                self.assertEqual(expected, entry["index_text"])
                self.assertEqual(excerpt, entry["context"]["excerpt"])
                self.assertFalse(entry["truncated"])
