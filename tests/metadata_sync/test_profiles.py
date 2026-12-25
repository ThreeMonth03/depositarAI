"""Production metadata cache tests: real bundles, fake transport, no
services."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from depositarai.operations.metadata_sync import (
    profiles,
    storage,
)
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from tests.metadata_sync.sync_fixture import SyncFixture, dataset


class ProfilesTests(SyncFixture):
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

    def test_twenty_files_reach_profile_validation_before_download(self):
        files = [self.root / str(n) for n in range(21)]
        with self.assertRaisesRegex(storage.SyncError, "profile_files"):
            self.sync(selection=ProfileSelection(profile_files=files))
        with self.assertRaisesRegex(
            ValueError, "^document_enrichment_profile_invalid$"
        ):
            self.sync(selection=ProfileSelection(profile_files=files[:20]))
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
