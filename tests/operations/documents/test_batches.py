"""Check the bundle and extractor identities bound to a batch plan."""

import json
from unittest.mock import patch

from depositarai.operations.documents import (
    batches,
    extractor,
)
from tests.support.batches import IMAGE, BatchFixture


class BatchTests(BatchFixture):
    def test_changed_manifest_plan_and_recipe_stop_before_acquisition(self):
        self.prepare()
        original = self.bundle
        self.bundle, _, _ = self.build(2, title="Changed")
        self.assert_run_refused("plan_changed")
        self.bundle = original
        with patch.object(extractor, "source_identity", return_value="c" * 64):
            self.assert_run_refused("tool_changed")
        with self.assertRaisesRegex(batches.BatchError, "plan_changed"):
            batches.run(self.bundle, self.state, "d" * 64)
        self.fetch.assert_not_called()

    def read_one_file_with(self, image):
        """Stop after one of the two files, read with this extractor."""
        with (
            patch.object(
                extractor,
                "source_identity",
                return_value=image["source_sha256"],
            ),
            patch.object(extractor, "build_image", return_value=image),
        ):
            self.prepare()
            self.run_batch(max_resources=1)
        self.assertEqual(1, self.status()["profile_count"])

    def test_legacy_checkpoint_requires_fresh_plan_for_new_extractor(self):
        legacy = dict(
            IMAGE,
            base_image=extractor.LEGACY_BASE_IMAGE,
            source_sha256=(
                "6f053634cd38d18354400359767a114c7e6673cab908748c0dbfbb8e2c00cb6c"
            ),
        )
        self.read_one_file_with(legacy)
        legacy_state, legacy_sha = self.state, self.plan_sha
        self.assert_run_refused("tool_changed")
        self.image.assert_not_called()
        self.assertEqual(1, self.fetch.call_count)

        self.state = self.root / "temurin-state"
        self.prepare()
        self.assertNotEqual(legacy_sha, self.plan_sha)
        self.assertEqual("completed", self.run_batch()["status"])
        self.image.assert_called_once()
        self.assertEqual(3, self.fetch.call_count)
        self.assertEqual(
            legacy, json.loads((legacy_state / "tool.json").read_bytes())
        )

    def test_previous_temurin_checkpoint_keeps_its_receipt(self):
        previous = dict(
            IMAGE,
            base_image=(
                "eclipse-temurin:21-jdk-jammy@sha256:"
                "4e61d0b3471137e239397789661f6adeaf8db9adcfae45916b22f628c8a32dc0"
            ),
            source_sha256=(
                "13ba82d17737b51434643ca7ec5cd0dd3760dcb9872a25174ec056023022ffa1"
            ),
        )
        self.read_one_file_with(previous)
        self.assert_run_refused("tool_changed")
        self.assertEqual(
            previous, json.loads((self.state / "tool.json").read_bytes())
        )

    def test_terminal_run_still_requires_matching_bundle_and_recipe(self):
        self.prepare()
        self.run_batch()
        self.image.reset_mock()
        before = self.fetch.call_count
        original = self.bundle
        self.bundle, _, _ = self.build(2, title="Changed")
        self.assert_run_refused("plan_changed")
        self.bundle = self.root / "missing-bundle"
        self.assert_run_refused("plan_changed")
        self.bundle = original
        with patch.object(extractor, "source_identity", return_value="c" * 64):
            self.assert_run_refused("tool_changed")
        self.assertEqual(self.run_batch()["attempted_count"], 0)
        self.assertEqual(self.fetch.call_count, before)
        self.image.assert_not_called()
