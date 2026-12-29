"""Check when a refresh may carry forward a sealed profile."""

import gzip
import json
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai.catalog.errors import BundleError
from depositarai.catalog.layout import RESOURCE_CONTEXT_NAME
from depositarai.operations.documents import controller, enrichment, sets
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from tests.support.profile_import import (
    RESOURCE,
    ProfileImportFixture,
)


class ResourceEnrichmentTests(ProfileImportFixture):
    def test_profile_layout_is_bound_to_the_file_across_carry(self):
        report = self.profile["result"]
        report["csv_read"] = {
            "encoding": "utf-8",
            "separator": None,
            "header_line": 1,
            "column_count": 1,
            "certain": False,
            "input_sha256": report["input_sha256"],
        }
        path = self.publish()
        # Supply the named record in memory. The real reader requires a
        # profile directory outside the working tree.
        selected = self.single_set(path)
        record = json.loads(selected.read_bytes())
        with (
            patch.object(sets, "read", return_value=(record, "a" * 64)),
            patch.object(
                enrichment,
                "_read_profile",
                return_value=(path.stem, self.profile),
            ),
        ):
            baseline = self.sync(
                selection=ProfileSelection(profile_set=selected)
            )
        document, entry = self.sealed_profile(self.carry(baseline))
        self.assertEqual(report["csv_read"], entry["csv_read"])
        layout = document["resource_context"][0]["csv_layout"]
        self.assertEqual((1,), layout["positions"])
        with self.assertRaises(TypeError):
            layout["header_line"] = 2
        self.assertNotIn("input_sha256", layout)

    def test_unchanged_resource_keeps_sealed_profile_and_document_digest(self):
        # Explicit admission normalizes twice, leaving a literal HTML entity
        # in the sealed column that another pass would decode.
        self.profile["result"]["columns"] = ["A &amp;amp;amp;amp;amp; B"]
        baseline = self.sync(
            selection=ProfileSelection(
                profile_set=self.single_set(self.publish())
            )
        )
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
                self.profile["result"]["text_truncated"] = original_truncated
                baseline = self.sync(
                    selection=ProfileSelection(
                        profile_set=self.single_set(self.publish())
                    )
                )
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
        self.base = self.sync()
        profile = self.make_profile()
        profile["result"].update(
            detected_mime="application/pdf",
            columns=[],
            text="A &amp;amp;amp;amp;amp; B",
            rows_observed=None,
        )
        baseline = self.sync(
            selection=ProfileSelection(
                profile_set=self.single_set(self.publish(profile))
            )
        )
        original, original_entry = self.sealed_profile(baseline)
        self.assertEqual("A &amp; B", original_entry["context"]["excerpt"])
        self.assertEqual("A &amp; B", original_entry["index_text"])

        document, entry = self.sealed_profile(self.carry(baseline))
        self.assertEqual(original_entry, entry)
        self.assertEqual(
            original["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )

    def assert_carry_counts(
        self,
        report: Mapping[str, Any],
        carried: int,
        missing: int,
        discarded: int,
    ):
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
        baseline = self.sync(
            selection=ProfileSelection(
                profile_set=self.single_set(self.publish())
            )
        )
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

    def test_a_missing_dataset_cannot_carry_a_profile(self):
        baseline = self.sync(
            selection=ProfileSelection(
                profile_set=self.single_set(self.publish())
            )
        )
        self.rows[0]["id"] = "00000000-0000-4000-8000-000000000002"
        self.assert_carry_counts(self.carry(baseline), 0, 1, 1)

    def test_profile_without_size_on_both_snapshots_is_not_carried(self):
        self.rows[0]["resources"][0].pop("size")
        self.base = self.sync()
        baseline = self.sync(
            selection=ProfileSelection(
                profile_set=self.single_set(self.publish(self.make_profile()))
            )
        )
        self.assert_carry_counts(self.carry(baseline), 0, 1, 1)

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
                self.base = self.sync()
                baseline = self.sync(
                    selection=ProfileSelection(
                        profile_set=self.single_set(
                            self.publish(self.make_profile())
                        )
                    )
                )
                resource["last_modified"] = after
                self.assert_carry_counts(self.carry(baseline), *expected)

    def tamper_sealed_profile(self, baseline: Mapping[str, Any]):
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
        baseline = self.sync(
            selection=ProfileSelection(
                profile_set=self.single_set(self.publish())
            )
        )
        self.tamper_sealed_profile(baseline)
        previous = (self.cache / "latest.json").read_bytes()
        fetches = self.fetches
        with self.assertRaises(BundleError):
            self.carry(baseline)
        self.assertEqual(fetches, self.fetches)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_profile_bytes_are_rechecked_after_the_source_scan(self):
        baseline = self.sync(
            selection=ProfileSelection(
                profile_set=self.single_set(self.publish())
            )
        )
        previous = (self.cache / "latest.json").read_bytes()
        fetches = self.fetches
        original_fetch = self.fetch

        def fetch(*args: Any):
            if self.fetches == fetches:
                self.tamper_sealed_profile(baseline)
            return original_fetch(*args)

        with (
            patch.object(self, "fetch", side_effect=fetch),
            self.assertRaisesRegex(
                controller.ProfileError, "document_catalog_changed"
            ),
        ):
            self.carry(baseline)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())
