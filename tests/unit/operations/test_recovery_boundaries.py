"""Catalog recovery boundaries with real metadata, locks and operation
receipts.

Domain owners are fake; these tests do not start Docker or prove runtime
health."""

from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from search.catalog.bundle import CatalogBundle
from search.operations import lifecycle, state
from search.operations.catalog import backend, runtime, vectors
from search.operations.config import GPUConfig, ProductConfig
from search.operations.state import (
    OPERATIONS,
    StateStore,
    locked_state,
    operation,
)


REVISION = "a" * 40


class RecoveryBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-recovery-test-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = ProductConfig(
            2,
            self.root / "product",
            self.root / "api-models",
            self.root / "embedding-models",
            self.root / "reranker-models",
            GPUConfig("GPU-a", ("GPU-b", "GPU-c"), "GPU-d"),
        )
        self.snapshot = self.root / "datasets.jsonl"
        self.snapshot.write_text(
            json.dumps(
                {
                    "id": "00000000-0000-4000-8000-000000000001",
                    "name": "test-dataset",
                    "title": "Public metadata",
                    "private": False,
                    "state": "active",
                    "type": "dataset",
                    "resources": [],
                }
            )
            + "\n"
        )
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(
            patch.object(lifecycle, "revision", return_value=REVISION)
        )
        self.vector_status = "vectors-complete"
        owners = (
            (backend, "prepare", self.prepare),
            (runtime, "stage_images", self.catalog_images),
            (runtime, "start", self.start),
            (vectors, "build", self.vectors),
        )
        self.owners = {
            name: self.patches.enter_context(
                patch.object(module, name, side_effect=owner)
            )
            for module, name, owner in owners
        }

    def assert_locked(self):
        with self.assertRaisesRegex(ValueError, "product_operation_busy"):
            with locked_state(self.config):
                self.fail("catalog owner ran without the product lock")

    def prepare(
        self,
        config,
        *,
        repo_root,
        bundle_path,
        manifest_sha256,
        revision,
        runner,
        catalog_revision=None,
    ):
        self.assert_locked()
        bundle = CatalogBundle.load(
            bundle_path, expected_manifest_sha256=manifest_sha256
        )
        work_root = config.state_root / ("catalog-" + bundle.bundle_id[:12])
        work_root.mkdir(mode=0o700, exist_ok=True)
        return {
            "schema_version": 1,
            "revision": catalog_revision or revision,
            "bundle_path": str(bundle_path),
            "manifest_sha256": manifest_sha256,
            "document_count": len(bundle.documents),
            "work_root": str(work_root),
        }

    def catalog_images(self, *args, **kwargs):
        self.assert_locked()
        return {"status": "images_staged", "services_started": False}

    def start(self, *args, **kwargs):
        self.assert_locked()
        return {"status": "running"}

    def vectors(
        self,
        config,
        plan,
        *,
        repo_root,
        runner,
        max_passes,
        wall_seconds,
        expected_inputs_sha256=None,
    ):
        self.assertIsNone(expected_inputs_sha256)
        self.assert_locked()
        bundle = CatalogBundle.load(
            Path(plan["bundle_path"]),
            expected_manifest_sha256=plan["manifest_sha256"],
        )
        complete = self.vector_status == "vectors-complete"
        return {
            "schema_version": 1,
            "revision": plan["revision"],
            "bundle_id": bundle.bundle_id,
            "manifest_sha256": plan["manifest_sha256"],
            "document_count": len(bundle.documents),
            "status": self.vector_status,
            "passes_this_invocation": 1,
            "done_count": len(bundle.documents) if complete else 0,
            "pending_count": 0 if complete else len(bundle.documents),
            "runtime_verified": True,
            "host_cleanup_verified": True,
            "active_changed": False,
        }

    def stage(self):
        return lifecycle.stage_catalog(self.config, snapshot=self.snapshot)

    def prepare_candidate(self):
        lifecycle.sync_metadata(self.config, snapshot=self.snapshot)
        lifecycle.prepare_index(self.config)

    def test_killed_prepare_query_only_allows_the_same_operator_to_resume(
        self,
    ):
        self.prepare_candidate()
        with locked_state(self.config) as store:
            with (
                self.assertRaises(KeyboardInterrupt),
                operation(store, "prepare-query", REVISION),
            ):
                raise KeyboardInterrupt
            (stopped,) = state.started_receipts(store)
            for name, revision in (
                ("prepare-query", "f" * 40),
                ("start-index", REVISION),
            ):
                with (
                    self.subTest(name=name, revision=revision),
                    self.assertRaisesRegex(
                        ValueError, "product_operation_recovery_required"
                    ),
                    operation(store, name, revision),
                ):
                    self.fail("unrelated operation entered")
            self.assertEqual("started", store.read(stopped)["status"])
            with operation(store, "prepare-query", REVISION):
                self.assertEqual("failed", store.read(stopped)["status"])
                self.assertEqual(
                    "OperationInterrupted", store.read(stopped)["error_type"]
                )
            self.assertEqual({}, state.started_receipts(store))

    def test_started_intent_blocks_all_operation_names_and_catalog_entrypoints(
        self,
    ):
        self.prepare_candidate()
        with locked_state(self.config) as store:
            store.write(
                "op-" + "1" * 32 + ".json",
                {
                    "schema_version": 1,
                    "operation": "import-index",
                    "source_revision": REVISION,
                    "status": "started",
                    "active_changed": False,
                },
            )
            for name in OPERATIONS:
                with self.subTest(operation=name):
                    with self.assertRaisesRegex(
                        ValueError, "product_operation_recovery_required"
                    ):
                        with operation(store, name, REVISION):
                            self.fail(
                                "interrupted import permitted "
                                "another operation"
                            )
        for owner in self.owners.values():
            owner.reset_mock()
        actions = (
            lifecycle.prepare_index,
            lifecycle.build_catalog_images,
            lifecycle.start_index,
            lifecycle.build_vectors,
        )
        for action in actions:
            with self.assertRaisesRegex(
                ValueError, "product_operation_recovery_required"
            ):
                action(self.config)
        with self.assertRaisesRegex(
            ValueError, "product_operation_recovery_required"
        ):
            lifecycle.sync_metadata(self.config, snapshot=self.snapshot)
        with self.assertRaisesRegex(
            ValueError, "product_operation_recovery_required"
        ):
            self.stage()
        for owner in self.owners.values():
            owner.assert_not_called()
        before = {
            path: path.read_bytes()
            for path in self.config.state_root.rglob("*")
            if path.is_file()
        }
        with patch.object(
            StateStore,
            "write",
            side_effect=AssertionError("status wrote state"),
        ):
            report = lifecycle.status(self.config)
        self.assertEqual("recovery_required", report["status"])
        self.assertFalse(report["runtime_verified"])
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_clean_checkpoint_resumes_vectors_without_sync_or_start(self):
        self.vector_status = "checkpoint"
        self.assertEqual("checkpoint", self.stage()["status"])
        for owner in self.owners.values():
            owner.reset_mock()
        self.vector_status = "vectors-complete"
        with patch.object(
            lifecycle.catalog_sync,
            "sync",
            side_effect=AssertionError("resynced metadata"),
        ):
            report = lifecycle.build_vectors(self.config)
        self.assertEqual("vectors-complete", report["status"])
        self.owners["build"].assert_called_once()
        for name in ("prepare", "stage_images", "start"):
            self.owners[name].assert_not_called()


if __name__ == "__main__":
    unittest.main()
