"""Production metadata cache tests: real bundles, fake transport, no
services."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from depositarai.operations.metadata_sync import (
    profiles,
    storage,
)
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from tests.catalog.test_catalog_bundle import _resource_enrichment
from tests.metadata_sync.sync_fixture import SyncFixture, dataset


class ProfilesTests(SyncFixture):
    def test_a_night_that_reads_files_still_warns_about_lost_notes(self):
        entry = _resource_enrichment()
        file = entry["context"]
        resource = {
            "id": file["resource_id"],
            "name": file["name"],
            "format": file["format"],
            "url": file["url"],
        }
        self.rows = [dataset(n) for n in range(1, 11)]
        self.rows[0].update(name="dataset-one", resources=[resource])
        baseline = self.baseline(self.sync())
        for row in self.rows:
            row["notes"] = ""

        def read_files(_routed, _built, context, _deadline):
            context[self.rows[0]["id"]] = [entry]
            return {"included": 1}

        report = self.sync(
            baseline=baseline,
            selection=ProfileSelection(
                carry_profiles=True, read_files=read_files
            ),
        )
        self.assertEqual(1, report["resource_profiles"]["included_count"])
        self.assertEqual(10, report["diff"]["lost_entries"]["notes"]["count"])

    def test_reader_without_carry_is_refused_before_download(self):
        reader = Mock()
        with self.assertRaisesRegex(storage.SyncError, "read_files"):
            self.sync(selection=ProfileSelection(read_files=reader))
        reader.assert_not_called()
        self.assertEqual([], self.calls)
        self.assertEqual([], list(self.cache.iterdir()))

    def test_profile_baseline_combination_refuses_before_cache_mutation(self):
        for options in (
            {
                "selection": ProfileSelection(
                    profile_baseline_bundle=self.root / "captured"
                )
            },
            {
                "selection": ProfileSelection(
                    profile_baseline_bundle=1, profile_set=self.root / "set"
                )
            },
        ):
            with self.subTest(options=options):
                with self.assertRaises(storage.SyncError):
                    self.sync(**options)
                self.assertEqual([], list(self.cache.iterdir()))
                self.assertEqual([], self.calls)

    def test_invalid_set_is_refused_before_reading_files(self):
        with (
            patch("depositarai.operations.documents.sets.read") as read,
            self.assertRaisesRegex(storage.SyncError, "profile_set"),
        ):
            self.sync(selection=ProfileSelection(profile_set=[self.root]))
        read.assert_not_called()
        self.assertEqual([], self.calls)
        self.assertEqual([], list(self.cache.iterdir()))

    def test_profile_baseline_comparison_keeps_types_and_remaining_fields(
        self,
    ):
        self.rows = [dataset()]
        baseline = self.sync()
        manifest = json.loads(
            (
                Path(baseline["bundle_path"]) / "bundle-manifest.json"
            ).read_bytes()
        )
        records_digest = "d" * 64
        content = profiles._profile_baseline_content(manifest, records_digest)
        recipe = deepcopy(manifest)
        recipe["bundle_id"] = "a" * 64
        recipe["builder"]["source_sha256"] = "b" * 64
        self.assertEqual(
            content, profiles._profile_baseline_content(recipe, records_digest)
        )
        for value in (1.0, True):
            with self.subTest(dataset_count=value, type=type(value)):
                changed = deepcopy(manifest)
                changed["dataset_count"] = value
                self.assertNotEqual(
                    content,
                    profiles._profile_baseline_content(
                        changed, records_digest
                    ),
                )
        changed = deepcopy(manifest)
        changed["normalization_counters"]["normalized_fields"] = 0
        self.assertNotEqual(
            content,
            profiles._profile_baseline_content(changed, records_digest),
        )
