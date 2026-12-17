"""Runtime epochs: which one is in force, what status reports and what
``retire-receipts`` keeps."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest

from search.operations import lifecycle
from search.operations.catalog import execution
from search.operations.deployment import process_identity, teardown
from search.operations.deployment.restart import epoch
from search.operations.lifecycle_errors import ProductLifecycleError
from search.operations.shared import private_io
from search.operations.state import locked_state
from tests.unit.deployment.test_composition import product

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]

REVISION = "a" * 40
SUCCESSOR = {
    "layer": "release",
    "container_ids": {"web": "1" * 64},
    "observed_sha256": "2" * 64,
    "sealed_sha256": "3" * 64,
}


def write_epoch(store, number, *, complete=True, superseded=(), **changes):
    """One epoch as a recovery leaves it; ``changes`` alter complete.json."""
    name = "epoch-%04d" % number
    parent = private_io.open_child_directory(
        store.fd, epoch.ROOT, create=epoch.ROOT not in os.listdir(store.fd)
    )
    try:
        fd = private_io.open_child_directory(parent, name, create=True)
    finally:
        os.close(parent)
    identity = {
        "schema_version": 1,
        "epoch": name,
        "revision": REVISION,
        "release_project": "depositar-ai-release-r",
        "standby_project": None,
        "activation_complete_sha256": "4" * 64,
    }
    intent = {
        **identity,
        "status": "recovery_started",
        "superseded_receipts": list(superseded),
    }
    try:
        private_io.write_json(fd, "intent.json", intent, max_bytes=4096)
        if complete:
            value = {
                **identity,
                "status": "runtime_recovered",
                "intent_sha256": execution.digest_record(intent),
                "successors": [SUCCESSOR],
                "release_acceptance": {},
                "gateway_acceptance": {},
                "runtime_verified": True,
                "active_changed": False,
                **changes,
            }
            private_io.write_json(fd, "complete.json", value, max_bytes=4096)
    finally:
        os.close(fd)
    return name


class EpochTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-epoch-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.fresh("state")

    def fresh(self, name):
        """A new empty state root."""
        self.config = replace(product(), state_root=self.root / name)
        with locked_state(self.config, create=True):
            pass

    def receipt(self, store, number, operation, status):
        store.write(
            "op-" + number * 32 + ".json",
            {
                "schema_version": 1,
                "operation": operation,
                "source_revision": REVISION,
                "status": status,
                "active_changed": False,
            },
        )

    def test_newest_completed_epoch_is_in_force(self):
        with locked_state(self.config) as store:
            self.assertEqual([], epoch.in_force(store))
            write_epoch(store, 1)
            write_epoch(store, 2, complete=False)
            self.assertEqual([SUCCESSOR], epoch.in_force(store))
            self.assertEqual(
                (
                    {
                        "epoch": "epoch-0001",
                        "revision": REVISION,
                        "release_project": "depositar-ai-release-r",
                        "standby_project": None,
                    },
                    {"runtime_recovery_incomplete"},
                    set(),
                ),
                epoch.status(store),
            )
            self.assertEqual(["epoch-0002"], epoch.retirable(store))

    def test_a_malformed_epoch_attests_nothing(self):
        for index, changes in enumerate(
            (
                {"successors": [dict(SUCCESSOR, layer="catalog")]},
                {"successors": [dict(SUCCESSOR, observed_sha256="3" * 64)]},
                {"intent_sha256": "0" * 64},
                {"runtime_verified": False},
            )
        ):
            with self.subTest(changes=changes):
                self.fresh("state-%d" % index)
                with locked_state(self.config) as store:
                    write_epoch(store, 1, **changes)
                    with self.assertRaisesRegex(
                        epoch.EpochError, "^runtime_recovery_epoch_invalid$"
                    ):
                        epoch.in_force(store)
                    self.assertEqual(
                        (None, {"runtime_epoch_invalid"}, set()),
                        epoch.status(store),
                    )

    def test_runtime_commands_refuse_an_invalid_epoch(self):
        with locked_state(self.config) as store:
            write_epoch(store, 1, runtime_verified=False)
        with (
            mock.patch.object(lifecycle, "revision", return_value=REVISION),
            mock.patch.object(
                lifecycle, "_start_release_locked", side_effect=AssertionError
            ),
            self.assertRaisesRegex(
                ProductLifecycleError, "^product_runtime_epoch_invalid$"
            ),
        ):
            lifecycle.start_release(self.config)

    def test_runtime_commands_install_the_successors_in_force(self):
        with locked_state(self.config) as store:
            write_epoch(store, 1)
        seen = []

        def start(*args, **kwargs):
            seen.append(process_identity._SUCCESSORS.get())
            return {}

        for action, owner in (
            ("start_inference", "_start_inference_locked"),
            ("start_release", "_start_release_locked"),
            ("prepare_gateway", "_prepare_gateway_locked"),
            ("activate_gateway", "_activate_gateway_locked"),
        ):
            with (
                mock.patch.object(
                    lifecycle, "revision", return_value=REVISION
                ),
                mock.patch.object(lifecycle, owner, side_effect=start),
            ):
                getattr(lifecycle, action)(self.config)
        self.assertEqual([(SUCCESSOR,)] * 4, seen)
        self.assertEqual((), process_identity._SUCCESSORS.get())

    def test_epochs_are_bounded(self):
        with locked_state(self.config) as store:
            for number in range(1, epoch.MAX_EPOCHS + 1):
                write_epoch(store, number, complete=number == 1)
            with self.assertRaisesRegex(
                epoch.EpochError, "^runtime_recovery_epoch_limit$"
            ):
                epoch.open_next(store)

    def test_status_drops_only_failed_recoveries_a_later_one_superseded(self):
        superseded = "op-" + "1" * 32 + ".json"
        with locked_state(self.config) as store:
            self.receipt(store, "1", "recover-runtime", "failed")
            write_epoch(store, 1, complete=False)
            write_epoch(store, 2, superseded=[superseded])
        summary = lifecycle.status(self.config)
        self.assertEqual("epoch-0002", summary["runtime_epoch"]["epoch"])
        self.assertEqual([], summary["recovery_reasons"])
        self.assertEqual(1, len(summary["operations"]))
        with locked_state(self.config) as store:
            self.receipt(store, "2", "start-release", "failed")
        self.assertEqual(
            ["operation_failed"],
            lifecycle.status(self.config)["recovery_reasons"],
        )

    def test_retire_receipts_keeps_the_epoch_in_force(self):
        with locked_state(self.config) as store:
            self.receipt(store, "1", "recover-runtime", "failed")
            for number in (1, 2, 3):
                write_epoch(store, number, complete=number != 3)
            report = teardown.retire_receipts(self.config, store)
            self.assertEqual(["epoch-0002"], epoch.names(store))
        self.assertEqual(2, report["runtime_epochs_retired"])
        retired = self.config.state_root / report["retired"]
        self.assertEqual(
            ["epoch-0001", "epoch-0003", "op-" + "1" * 32 + ".json"],
            sorted(
                name for name in os.listdir(retired) if name != "retired.json"
            ),
        )
        self.assertEqual([], lifecycle.status(self.config)["recovery_reasons"])


if __name__ == "__main__":
    unittest.main()
