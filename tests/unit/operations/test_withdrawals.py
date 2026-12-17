"""Withdrawal list maintenance on a real synced catalog, without network."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search import eligibility
from search.operations import cli, lifecycle, withdrawals
from search.operations.config import GPUConfig, ProductConfig
from search.operations.metadata import source, visibility
from search.operations.state import locked_state, operation_receipts
from tests.unit.operations.metadata.fixtures import keyset_page

REVISION = "a" * 40
NOW = 1796472000  # 2026-12-05T12:00:00Z
IDS = [f"00000000-0000-4000-8000-00000000000{index}" for index in (1, 2, 3)]
NAMES = ["alpha", "beta", "gamma"]


def dataset(index):
    return {
        "id": IDS[index],
        "name": NAMES[index],
        "title": "Public metadata " + NAMES[index],
        "private": False,
        "state": "active",
        "type": "dataset",
        "resources": [],
    }


class WithdrawalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-withdrawal-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.config = ProductConfig(
            2,
            root / "product",
            root / "api-models",
            root / "embedding-models",
            root / "reranker-models",
            GPUConfig("GPU-a", ("GPU-b", "GPU-c"), "GPU-d"),
        )
        self.addCleanup(patch.stopall)
        patch.object(lifecycle, "revision", return_value=REVISION).start()
        rows = [dataset(index) for index in range(3)]
        lifecycle.sync_metadata(
            self.config,
            fetch=lambda after_id, size, _deadline: keyset_page(
                rows, after_id, size
            ),
        )
        self.directory = self.config.state_root / eligibility.DIRECTORY
        self.asked = []

    def check(self, public=NAMES, answers=None):
        answers = answers or {}

        def state(key, _deadline):
            self.asked.append(key)
            return answers.get(key, visibility.UNKNOWN)

        return lifecycle.check_visibility(
            self.config,
            names=lambda _deadline: frozenset(public),
            state=state,
            clock=lambda: NOW,
        )

    def listed(self):
        return eligibility.Reader(self.directory).current()

    def receipts(self):
        with locked_state(self.config) as store:
            return [
                item["operation"]
                for item in operation_receipts(store)
                if item["operation"] != "sync"
            ]

    def last_check(self):
        with locked_state(self.config) as store:
            return store.read(withdrawals.LAST_CHECK)

    def test_a_missing_name_is_withdrawn_only_on_a_definite_answer(self):
        report = self.check(
            public=["alpha"],
            answers={IDS[1]: visibility.NOT_FOUND},
        )
        self.assertEqual("checked", report["status"])
        self.assertTrue(report["changed"])
        self.assertEqual([IDS[1]], report["withdrawn"])
        self.assertEqual(1, report["unknown"])
        self.assertEqual(sorted(IDS[1:]), sorted(self.asked))
        value = self.listed()
        self.assertEqual(
            {
                IDS[1]: {
                    "evidence": "not_found",
                    "observed_at": "2026-12-05T12:00:00Z",
                }
            },
            {key: dict(entry) for key, entry in value.datasets.items()},
        )
        self.assertEqual(value.report(), report["eligibility"])
        self.assertEqual(["check-visibility"], self.receipts())
        self.assertEqual(
            {"status": "checked", "withdrawn": 1, "unknown": 1},
            {
                key: self.last_check()[key]
                for key in ("status", "withdrawn", "unknown")
            },
        )
        # The API's mount source is private to the operator.
        for path, mode in (
            (self.directory, 0o700),
            (self.directory / eligibility.FILE_NAME, 0o600),
        ):
            self.assertEqual(mode, stat.S_IMODE(path.stat().st_mode))

    def test_a_check_without_changes_writes_no_receipt(self):
        for _ in range(3):
            report = self.check()
            self.assertFalse(report["changed"])
        self.assertEqual([], self.asked)
        self.assertEqual([], self.receipts())
        self.assertFalse(self.directory.exists())
        self.assertEqual(0, self.last_check()["missing"])
        with locked_state(self.config) as store:
            self.assertEqual(
                eligibility.EMPTY.report(),
                withdrawals.summary(store)["list"],
            )

    def test_mount_preparation_preserves_an_existing_list(self):
        with locked_state(self.config) as store:
            withdrawals.prepare_mount(store, create=True)
        self.assertEqual(eligibility.EMPTY, self.listed())
        lifecycle.withdraw_dataset(self.config, dataset_id=IDS[0])
        before = self.listed()
        with locked_state(self.config) as store:
            withdrawals.prepare_mount(store, create=False)
        self.assertEqual(before, self.listed())

    def test_existing_mount_requires_a_list_for_readers_and_writers(self):
        self.directory.mkdir(mode=0o700)
        with locked_state(self.config) as store:
            with self.assertRaises(eligibility.EligibilityError):
                withdrawals.prepare_mount(store, create=True)
            with self.assertRaises(eligibility.EligibilityError):
                withdrawals.current(store)
        self.assertFalse((self.directory / eligibility.FILE_NAME).exists())

    def test_public_again_restores_automatic_entries_but_never_manual(self):
        lifecycle.withdraw_dataset(
            self.config, dataset_id=IDS[0], clock=lambda: NOW
        )
        self.check(public=["gamma"], answers={IDS[1]: visibility.PRIVATE})
        self.assertEqual({IDS[0], IDS[1]}, self.listed().ids)
        self.asked.clear()
        # An older catalog listing the dataset again is not evidence.
        report = self.check(answers={key: visibility.PUBLIC for key in IDS})
        self.assertEqual([IDS[1]], report["restored"])
        self.assertEqual([IDS[1]], self.asked)
        self.assertEqual({IDS[0]}, self.listed().ids)
        self.assertEqual(3, self.listed().version)
        # Unknown answers keep an automatic entry.
        self.check(public=["gamma"], answers={IDS[1]: visibility.PRIVATE})
        self.check(answers={IDS[1]: visibility.UNKNOWN})
        self.assertEqual({IDS[0], IDS[1]}, self.listed().ids)

    def test_manual_restore_removes_any_entry(self):
        lifecycle.withdraw_dataset(self.config, dataset_id=IDS[2])
        report = lifecycle.restore_dataset(self.config, dataset_id=IDS[2])
        self.assertEqual("restored", report["status"])
        self.assertEqual(frozenset(), self.listed().ids)
        self.assertEqual(2, self.listed().version)
        self.assertEqual(
            ["withdraw-dataset", "restore-dataset"],
            sorted(self.receipts())[::-1],
        )

    def test_invalid_requests_change_nothing_and_leave_no_receipt(self):
        lifecycle.withdraw_dataset(self.config, dataset_id=IDS[0])
        before = (self.directory / eligibility.FILE_NAME).read_bytes()
        for action, dataset_id, code in (
            (lifecycle.withdraw_dataset, "not-an-id", "dataset_invalid"),
            (lifecycle.withdraw_dataset, "A" + IDS[0][1:], "dataset_invalid"),
            (
                lifecycle.withdraw_dataset,
                "00000000-0000-4000-8000-000000000009",
                "dataset_unknown",
            ),
            (lifecycle.withdraw_dataset, IDS[0], "already_manual"),
            (lifecycle.restore_dataset, IDS[1], "not_listed"),
        ):
            with self.subTest(code=code):
                with self.assertRaisesRegex(
                    withdrawals.WithdrawalError, "withdrawal_" + code
                ):
                    action(self.config, dataset_id=dataset_id)
        self.assertEqual(
            before, (self.directory / eligibility.FILE_NAME).read_bytes()
        )
        self.assertEqual(["withdraw-dataset"], self.receipts())

    def test_many_missing_names_look_like_an_upstream_fault(self):
        with patch.object(withdrawals, "ANOMALY_MINIMUM", 1):
            report = self.check(
                public=["alpha"],
                answers={key: visibility.NOT_FOUND for key in IDS},
            )
        self.assertEqual("anomaly", report["status"])
        self.assertFalse(report["changed"])
        self.assertEqual(2, report["missing"])
        self.assertEqual([], self.asked)
        self.assertFalse(self.directory.exists())
        self.assertEqual("anomaly", self.last_check()["status"])
        options = SimpleNamespace(command="check-visibility")
        self.assertEqual(1, cli._exit_status(options, report))
        self.assertEqual(
            0, cli._exit_status(options, {**report, "status": "checked"})
        )

    def test_confirmations_are_bounded_per_check(self):
        with patch.object(withdrawals, "MAX_CONFIRMATIONS", 1):
            report = self.check(
                public=["alpha"],
                answers={key: visibility.NOT_FOUND for key in IDS},
            )
        self.assertEqual([IDS[1]], report["withdrawn"])
        self.assertEqual(1, report["unknown"])

    def test_source_failure_is_recorded_and_changes_nothing(self):
        def unavailable(_deadline):
            raise source.MetadataSourceError("down", code="timeout")

        with self.assertRaisesRegex(
            withdrawals.WithdrawalError, "withdrawal_source_unavailable"
        ) as caught:
            lifecycle.check_visibility(
                self.config, names=unavailable, clock=lambda: NOW
            )
        self.assertEqual(
            {
                "status": "failed",
                "error_code": "withdrawal_source_unavailable",
            },
            {key: self.last_check()[key] for key in ("status", "error_code")},
        )
        self.assertEqual([], self.receipts())
        self.assertEqual(
            "withdrawal_source_unavailable",
            cli._operator_error_code(caught.exception, "check-visibility"),
        )

    def test_a_busy_product_lock_skips_the_check(self):
        with locked_state(self.config):
            report = self.check(public=[])
        self.assertEqual(
            {
                "schema_version": 1,
                "status": "skipped",
                "reason": "product_operation_busy",
            },
            report,
        )
        self.assertEqual([], self.asked)

    def test_invalid_published_list_stops_changes_and_shows_in_status(self):
        self.directory.mkdir(mode=0o700)
        path = self.directory / eligibility.FILE_NAME
        path.write_bytes(b"{}\n")
        os.chmod(path, 0o600)
        with self.assertRaises(eligibility.EligibilityError):
            self.check(public=["alpha"])
        with self.assertRaises(eligibility.EligibilityError):
            lifecycle.withdraw_dataset(self.config, dataset_id=IDS[0])
        self.assertEqual(b"{}\n", path.read_bytes())
        self.assertEqual(
            {"status": "invalid"},
            lifecycle.status(self.config)["withdrawals"]["list"],
        )

    def test_retired_receipts_leave_the_list_in_effect(self):
        lifecycle.withdraw_dataset(self.config, dataset_id=IDS[0])
        lifecycle.retire_receipts(self.config)
        self.assertEqual([], self.receipts())
        self.assertEqual({IDS[0]}, self.listed().ids)

    def test_timer_example_runs_the_check_command(self):
        root = Path(__file__).resolve().parents[3] / "deploy/systemd"
        service = (
            root / "depositarai-visibility-check.service.example"
        ).read_text(encoding="utf-8")
        timer = (
            root / "depositarai-visibility-check.timer.example"
        ).read_text(encoding="utf-8")
        command = next(
            line.removeprefix("ExecStart=").split()
            for line in service.splitlines()
            if line.startswith("ExecStart=")
        )
        self.assertEqual(["-I", "-S", "-B"], command[1:4])
        self.assertTrue(command[4].endswith("scripts/depositarai.py"))
        options = cli.parser().parse_args(command[5:])
        self.assertEqual("check-visibility", options.command)
        # The documented maximum delay adds these three settings.
        self.assertIn("OnUnitActiveSec=1h", timer)
        self.assertIn("RandomizedDelaySec=5min", timer)
        self.assertIn("TimeoutStartSec=300", service)
        self.assertLess(withdrawals.CHECK_SECONDS, 300)

    def test_cli_names_the_commands_and_requires_a_dataset(self):
        arguments = cli.parser()
        for argv in (
            ["--config", "c.json", "check-visibility"],
            ["--config", "c.json", "withdraw-dataset", "--dataset-id", IDS[0]],
            ["--config", "c.json", "restore-dataset", "--dataset-id", IDS[0]],
        ):
            with self.subTest(argv=argv):
                arguments.parse_args(argv)
        with (
            self.assertRaises(SystemExit),
            patch("sys.stderr"),
        ):
            arguments.parse_args(["--config", "c.json", "withdraw-dataset"])


if __name__ == "__main__":
    unittest.main()
