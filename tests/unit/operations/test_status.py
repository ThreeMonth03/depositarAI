"""Local status reports sealed staging and recovery evidence."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest

from search.catalog.errors import BundleError
from search.operations import lifecycle, local_status, state
from tests.unit.deployment.test_composition import product

pytestmark = pytest.mark.unit

REVISION = "a" * 40
BUNDLE = "b" * 64
MANIFEST = "c" * 64


class LocalStatusTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-local-status-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = replace(product(), state_root=self.root / "product")
        self.addCleanup(mock.patch.stopall)
        mock.patch(
            "subprocess.run", side_effect=AssertionError("no process IO")
        ).start()

    def initialize(self):
        with state.locked_state(self.config, create=True):
            pass

    def receipt(self, name="sync", status="staged"):
        self.initialize()
        with state.locked_state(self.config) as store:
            number = len(state.operation_receipts(store))
            store.write(
                f"op-{number:032x}.json",
                {
                    "schema_version": 1,
                    "operation": name,
                    "source_revision": REVISION,
                    "status": status,
                    "active_changed": False,
                },
            )

    def status(self):
        result = lifecycle.status(self.config)
        self.assertIs(result["runtime_verified"], False)
        return result

    def test_absent_and_empty_initialized_state_do_not_invent_activation(self):
        result = self.status()
        self.assertEqual("not_initialized", result["status"])
        self.assertFalse(self.config.state_root.exists())
        self.initialize()
        result = self.status()
        self.assertEqual("staged", result["status"])
        self.assertEqual([], result["operations"])

    def test_catalog_staging_and_clean_checkpoint_receipts_remain_staged(self):
        for name in (
            "sync",
            "prepare-index",
            "build-catalog-images",
            "start-index",
            "import-index",
            "reconcile-index",
            "build-vectors",
        ):
            self.receipt(name)
        result = self.status()
        self.assertEqual("staged", result["status"])
        self.assertEqual([], result["recovery_reasons"])

    def test_failed_and_interrupted_operations_require_recovery(self):
        for name, status in (("sync", "failed"), ("prepare-index", "started")):
            self.receipt(name, status)
        result = self.status()
        self.assertEqual("recovery_required", result["status"])
        self.assertEqual(
            ["operation_failed", "operation_incomplete"],
            result["recovery_reasons"],
        )

    def test_successful_app_preparation_is_distinct_from_catalog_only(self):
        for name in (
            "build-images",
            "prepare-secrets",
            "start-inference",
            "prepare-query",
            "start-release",
            "prepare-gateway",
            "package-product",
        ):
            with self.subTest(operation=name):
                self.receipt(name)
                result = self.status()
                self.assertEqual("partially_prepared", result["status"])

    def test_artifact_without_operation_is_partial_and_secrets_unread(
        self,
    ):
        self.initialize()
        secrets = self.config.state_root / "secrets"
        secrets.mkdir(mode=0o700)
        (secrets / "api_key").write_text("PRIVATE_SENTINEL")
        result = self.status()
        self.assertEqual("partially_prepared", result["status"])
        self.assertNotIn("PRIVATE_SENTINEL", json.dumps(result))

    def test_application_artifact_links_and_wrong_modes_require_recovery(self):
        self.initialize()
        path = self.config.state_root / "gateway"
        path.symlink_to(self.root / "missing")
        self.assertEqual(
            ["artifact_invalid"], self.status()["recovery_reasons"]
        )
        path.unlink()
        path.mkdir(mode=0o755)
        with state.locked_state(self.config) as store:
            result = local_status.classify_local_state(store, [])
        self.assertEqual(["artifact_invalid"], result["recovery_reasons"])

    def test_missing_candidate_bundle_is_not_mistaken_for_absent_candidate(
        self,
    ):
        self.initialize()
        with state.locked_state(self.config) as store:
            store.write(
                "candidate.json",
                {
                    "schema_version": 1,
                    "source_revision": REVISION,
                    "bundle_path": str(
                        store.root / "cache/bundles" / ("sha256-" + BUNDLE)
                    ),
                    "bundle_id": BUNDLE,
                    "manifest_sha256": MANIFEST,
                    "document_count": 1,
                    "receipt_path": "unused",
                },
            )
        with self.assertRaises(BundleError):
            self.status()

    def test_broken_state_root_symlink_is_not_not_initialized(self):
        self.config.state_root.symlink_to(self.root / "missing")
        with self.assertRaises((OSError, ValueError)):
            self.status()

    def test_status_keeps_the_existing_configuration_and_lock_barriers(self):
        self.initialize()
        with state.locked_state(self.config):
            with self.assertRaisesRegex(ValueError, "busy"):
                self.status()
        with self.assertRaisesRegex(ValueError, "configuration_mismatch"):
            lifecycle.status(
                replace(self.config, api_model_root=self.root / "other")
            )
