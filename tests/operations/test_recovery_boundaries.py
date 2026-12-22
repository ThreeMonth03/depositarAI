"""An interrupted operation blocks later ones until a person looks at it."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from search.operations import lifecycle
from search.operations.config import GPUConfig, ProductConfig
from search.operations.state import (
    OPERATIONS,
    StateStore,
    locked_state,
    operation,
)

pytestmark = pytest.mark.unit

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
        revision = patch.object(lifecycle, "revision", return_value=REVISION)
        revision.start()
        self.addCleanup(revision.stop)

    def test_started_intent_blocks_every_operation_and_metadata_sync(self):
        lifecycle.sync_metadata(self.config, snapshot=self.snapshot)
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
        with self.assertRaisesRegex(
            ValueError, "product_operation_recovery_required"
        ):
            lifecycle.sync_metadata(self.config, snapshot=self.snapshot)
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


if __name__ == "__main__":
    unittest.main()
