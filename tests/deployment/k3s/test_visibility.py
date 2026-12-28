"""Exercise the k3s writer through its ConfigMap and source boundaries."""

import json
import os
import re
import runpy
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest

from depositarai import eligibility, private_io
from depositarai.operations import refresh_policy, withdrawals
from depositarai.operations.deployment.refresh import (
    candidate,
    difference,
    status,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import record as journal
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.metadata_sync import visibility
from depositarai.operations.shared.paths import repository_root
from tests.support.handbook import PAGES, refresh_options

IDS = [f"00000000-0000-4000-8000-{n:012d}" for n in range(3)]
CATALOG = dict(zip(IDS, ("first", "second", "third"), strict=True))


def datasets(names):
    return {
        key: watchdog.Dataset(name, name, name) for key, name in names.items()
    }


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.enterContext(
            patch.object(
                status, "STATUS_FILE", Path(self.root) / "last-run.json"
            )
        )
        self.configmap = {
            "metadata": {
                "name": "eligibility-fixture",
                "uid": "fixture-uid",
                "resourceVersion": "12",
            },
            "data": {
                eligibility.FILE_NAME: eligibility.encode(0, {}).decode()
            },
        }
        self.cluster = SimpleNamespace(
            deadline=float("inf"),
            get=lambda *_: self.configmap,
            call=self.patch_configmap,
        )
        self.calls = []
        self.enterContext(patch.object(private_io, "locked_directory"))
        self.enterContext(
            patch.object(refresh_cluster, "Cluster", return_value=self.cluster)
        )
        self.active = {}
        self.enterContext(
            patch.object(
                watchdog,
                "routed_inputs",
                return_value=watchdog.RoutedInputs(
                    self.active, "eligibility-fixture"
                ),
            )
        )
        self.enterContext(
            patch.object(
                watchdog, "catalog_datasets", return_value=datasets(CATALOG)
            )
        )
        self.sleep = self.enterContext(patch.object(withdrawals.time, "sleep"))
        self.write_file = self.enterContext(
            patch.object(refresh_export, "_write")
        )

    def patch_configmap(self, *args, body):
        self.assertEqual(
            ("patch", "configmap", "eligibility-fixture"), args[:3]
        )
        self.calls.append(body)
        for action in body:
            section, key = action["path"].strip("/").split("/")
            if action["op"] == "test":
                if self.configmap[section][key] != action["value"]:
                    raise subprocess.CalledProcessError(1, "kubectl")
            else:
                self.configmap[section][key] = action["value"]

    def check(self, names, answers):
        with (
            patch.object(visibility, "public_names", return_value=set(names)),
            patch.object(visibility, "dataset_state", side_effect=answers),
        ):
            return watchdog.run({"root": self.root}, watchdog.CHECK)

    def run_cli(self, *arguments, command="withdrawals", **settings):
        root = repository_root()
        launcher = root / "scripts/depositarai.py"
        stdout, stderr = StringIO(), StringIO()
        with TemporaryDirectory() as temporary:
            config = Path(temporary) / "config.json"
            config.write_text(json.dumps({"root": temporary, **settings}))
            argv = [str(launcher), command, str(config), *arguments]
            with (
                patch.object(sys, "argv", argv),
                patch.object(sys, "path", list(sys.path)),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as result,
            ):
                runpy.run_path(str(launcher), run_name="__main__")
        return result.exception.code, stdout.getvalue(), stderr.getvalue()

    def test_the_previous_timer_still_checks_the_catalog(self):
        with patch.object(
            visibility, "public_names", return_value=set(CATALOG.values())
        ):
            code, output, _ = self.run_cli(
                "check-visibility", command="k3s-visibility"
            )
        self.assertEqual(0, code)
        self.assertEqual("checked", json.loads(output)["status"])

    def test_hourly_check_reports_an_unreadable_certificate_without_secrets(
        self,
    ):
        with (
            patch.object(
                visibility, "public_names", return_value=set(CATALOG.values())
            ),
            patch.object(
                subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(
                    1, "private", stderr=b"private"
                ),
            ),
        ):
            code, output, errors = self.run_cli(
                watchdog.CHECK, kubeconfig="private"
            )
        self.assertEqual((code, errors), (0, ""))
        self.assertNotIn("private", output)
        report = json.loads(output)
        self.assertEqual(report["status"], "checked")
        self.assertEqual(
            report["kubeconfig"], {"code": "refresh_certificate_unavailable"}
        )

    def test_name_withdraws_exactly_one_id_and_repeats_safely(self):
        options = refresh_options(
            "withdraw-a-dataset.md", "Withdraw a dataset", "withdrawals"
        )
        catalog = {**CATALOG, IDS[1]: "roadside-trees"}
        with patch.object(
            watchdog, "catalog_datasets", return_value=datasets(catalog)
        ):
            self.check_name_withdrawal(options)

    def check_name_withdrawal(self, options):
        code, output, message = self.run_cli(*options)
        self.assertEqual(0, code)
        # Taking it back needs the ID, and the name shows the right one.
        self.assertEqual(
            {
                "status": "withdrawn",
                "dataset_id": IDS[1],
                "dataset_name": "roadside-trees",
            },
            {
                key: json.loads(output)[key]
                for key in ("status", "dataset_id", "dataset_name")
            },
        )
        self.assertEqual(1, len(message.splitlines()))
        self.assertIn("minute", message)
        listed = self.configmap["data"][eligibility.FILE_NAME]
        self.assertEqual({IDS[1]}, eligibility.parse(listed.encode()).ids)

        code, _, errors = self.run_cli(*options)
        self.assertEqual(1, code)
        self.assertIn("withdrawal_already_manual", errors)
        self.assertEqual(1, len(self.calls))

    def test_missing_and_ambiguous_names_change_nothing(self):
        catalog = {**CATALOG, IDS[0]: "second"}
        with patch.object(
            watchdog, "catalog_datasets", return_value=datasets(catalog)
        ):
            for name, reason in (
                ("Second", "withdrawal_dataset_unknown"),
                ("second", "withdrawal_dataset_ambiguous"),
            ):
                code, output, errors = self.run_cli(
                    "add", "--dataset-name", name
                )
                self.assertEqual((1, ""), (code, output))
                first, message = errors.splitlines()
                self.assertEqual(reason, json.loads(first[3:])["reason"])
                self.assertTrue(message)
        self.assertEqual([], self.calls)
        self.write_file.assert_not_called()

    def test_name_cannot_bypass_a_refused_list_update(self):
        original = self.configmap["data"].copy()
        self.cluster.call = Mock(
            side_effect=subprocess.CalledProcessError(1, "fixture")
        )
        code, _, errors = self.run_cli("add", "--dataset-name", "third")
        self.assertEqual(1, code)
        self.assertIn("list_not_changed", errors)
        self.assertEqual(original, self.configmap["data"])

    def test_launcher_runs_scheduled_and_manual_commands(self):
        with patch.object(
            visibility, "public_names", return_value=set(CATALOG.values())
        ):
            code, output, errors = self.run_cli(watchdog.CHECK)
        self.assertEqual(0, code)
        self.assertEqual("checked", json.loads(output)["status"])
        self.assertEqual("", errors)
        checked = self.configmap["data"][eligibility.CHECKED_AT]

        for command, expected, count in (
            (watchdog.WITHDRAW, "withdrawn", 1),
            (watchdog.RESTORE, "restored", 0),
        ):
            with self.subTest(command=command):
                code, output, errors = self.run_cli(
                    command, "--dataset-id", IDS[0]
                )
                self.assertEqual(0, code)
                self.assertEqual(
                    int(command == "add"), len(errors.splitlines())
                )
                report = json.loads(output)
                self.assertEqual(expected, report["status"])
                self.assertEqual(count, report["withdrawals"]["count"])
                self.assertEqual(
                    checked, self.configmap["data"][eligibility.CHECKED_AT]
                )

    def existing_download(self):
        archive = refresh_export.offered(self.root)
        archive.parent.mkdir(parents=True, mode=0o700)
        archive.touch()
        return archive

    def test_withdrawal_syncs_the_download_folder_before_the_patch(self):
        archive = self.existing_download()
        events = []
        unlink, sync = os.unlink, os.fsync

        def remove(name, *, dir_fd):
            self.assertEqual(archive.name, name)
            self.assertTrue(
                os.path.samestat(os.fstat(dir_fd), archive.parent.stat())
            )
            events.append(("unlink", dir_fd))
            unlink(name, dir_fd=dir_fd)

        def flush(fd):
            events.append(("sync", fd))
            sync(fd)

        with (
            patch.object(os, "unlink", remove),
            patch.object(os, "fsync", flush),
            patch.object(self.cluster, "call") as commit,
        ):
            commit.side_effect = lambda *a, **kw: events.append(
                ("patch", None)
            )
            watchdog.run({"root": self.root}, watchdog.WITHDRAW, IDS[0])

        self.assertFalse(archive.exists())
        self.assertEqual([op for op, _ in events], ["unlink", "sync", "patch"])
        self.assertEqual(events[0][1], events[1][1])

    def test_failed_directory_sync_blocks_patch_and_retry_syncs_again(self):
        archive = self.existing_download()
        sync = os.fsync

        def fail(fd):
            self.assertFalse(archive.exists())
            raise OSError("directory sync failed")

        with patch.object(os, "fsync", fail), self.assertRaises(OSError):
            watchdog.run({"root": self.root}, watchdog.WITHDRAW, IDS[0])
        self.assertEqual([], self.calls)
        self.assertFalse(archive.exists())

        def retry(fd):
            self.assertTrue(
                os.path.samestat(os.fstat(fd), archive.parent.stat())
            )
            self.assertEqual([], self.calls)
            sync(fd)

        with patch.object(os, "fsync", side_effect=retry) as flush:
            watchdog.run({"root": self.root}, watchdog.WITHDRAW, IDS[0])
        flush.assert_called_once()
        self.assertEqual(1, len(self.calls))

    def test_nightly_withdrawal_retries_directory_sync_before_publishing(self):
        archive = self.existing_download()

        def withdraw():
            watchdog.publish_missing(
                self.cluster,
                self.root,
                self.configmap,
                eligibility.EMPTY,
                {IDS[0]: visibility.PRIVATE},
            )

        with (
            patch.object(watchdog, "publish") as publish,
            patch.object(os, "fsync", side_effect=[OSError, None]) as sync,
        ):
            with self.assertRaises(OSError):
                withdraw()
            self.assertFalse(archive.exists())
            publish.assert_not_called()
            withdraw()
            self.assertEqual(sync.call_count, 2)
            publish.assert_called_once()

    def test_a_changed_list_replaces_the_file_for_download(self):
        file = self.existing_download()

        def run(command, *arguments):
            config = Path(self.root) / "config.json"
            config.write_text(json.dumps({"root": self.root}))
            argv = ["withdrawals", str(config), command, *arguments]
            with (
                patch.object(sys, "argv", argv),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()),
            ):
                return watchdog.main()

        with patch.object(
            visibility, "public_names", return_value=set(CATALOG.values())
        ):
            self.assertEqual(0, run(watchdog.CHECK))
            self.assertTrue(file.exists())
            [write] = self.write_file.call_args_list
            self.assertEqual({"root": self.root}, write.args[0])
            self.assertEqual({"keep_current": True}, write.kwargs)
            # The file goes first, also if the new list can't be stored.
            self.cluster.call = lambda *_args, **_kwargs: self.fail()
            with self.assertRaises(AssertionError):
                run(watchdog.WITHDRAW, "--dataset-id", IDS[0])
            self.assertFalse(file.exists())
            self.cluster.call = self.patch_configmap
            run(watchdog.WITHDRAW, "--dataset-id", IDS[0])
            self.assertEqual(2, self.write_file.call_count)

    def test_launcher_reports_busy_timers_and_manual_operations_differently(
        self,
    ):
        with patch.object(
            private_io, "locked_directory", side_effect=BlockingIOError
        ):
            scheduled = self.run_cli(watchdog.CHECK)
            manual = self.run_cli(watchdog.WITHDRAW, "--dataset-id", IDS[0])
        report = {"status": "skipped", "reason": "refresh_lock_busy"}
        self.assertEqual(
            (0, report, ""),
            (scheduled[0], json.loads(scheduled[1]), scheduled[2]),
        )
        self.assertEqual(1, manual[0])
        self.assertEqual("", manual[1])
        self.assertTrue(manual[2].startswith("<3>"))
        self.assertEqual(
            report, json.loads(manual[2].splitlines()[0].removeprefix("<3>"))
        )
        self.assertEqual([], self.calls)

    def test_an_incomplete_check_without_changes_does_not_write(self):
        with patch.object(withdrawals, "MAX_CONFIRMATIONS", 0):
            self.check(["first"], [])
            self.calls.clear()
            self.check(["first"], [])
        self.assertFalse(self.calls)

    def test_a_late_answer_cannot_update_the_list_or_its_timestamp(self):
        with (
            patch.object(watchdog, "time") as clock,
            self.assertRaises(withdrawals.WithdrawalError),
        ):
            clock.monotonic.side_effect = [0, 0, withdrawals.CHECK_SECONDS]
            self.check(["second", "third"], [visibility.PRIVATE])
        self.assertFalse(self.calls)

    def test_approval_of_an_edit_does_not_approve_a_removal(self):
        with (
            patch.object(withdrawals, "ANOMALY_MINIMUM", 1),
            patch.object(
                difference, "accepted", return_value={(IDS[0], "a" * 64)}
            ),
        ):
            self.assertEqual("anomaly", self.check(["third"], [])["status"])
        self.assertFalse(self.calls)

    def test_success_no_change_updates_freshness_without_changing_list(self):
        self.assertEqual("checked", self.check(CATALOG.values(), [])["status"])
        self.assertEqual(
            eligibility.encode(0, {}).decode(),
            self.configmap["data"][eligibility.FILE_NAME],
        )
        self.assertGreater(
            int(self.configmap["data"][eligibility.CHECKED_AT]), 0
        )
        self.assertEqual(
            ["/metadata/uid", "/metadata/resourceVersion", "/data/checked_at"],
            [action["path"] for action in self.calls[0]],
        )

    def test_failed_confirmation_discards_previously_confirmed_change(self):
        with self.assertRaisesRegex(
            withdrawals.WithdrawalError, "source_unavailable"
        ):
            self.check(["third"], [visibility.PRIVATE, visibility.UNKNOWN])
        self.assertEqual([], self.calls)

    def test_failed_listing_preserves_list_and_freshness(self):
        with (
            patch.object(visibility, "public_names", side_effect=OSError),
            self.assertRaisesRegex(
                withdrawals.WithdrawalError, "source_unavailable"
            ),
        ):
            watchdog.run({"root": self.root}, watchdog.CHECK)
        self.assertEqual([], self.calls)

    def test_change_limit_needs_an_approval_and_still_asks_for_each(self):
        with patch.object(withdrawals, "ANOMALY_MINIMUM", 1):
            report = self.check(["third"], [])
            self.assertEqual(
                ("anomaly", "withdrawal_missing_limit"),
                (report["status"], report["reason"]),
            )
            self.assertEqual([], self.calls)
            [entry] = difference.run({"root": self.root})["differences"]
            self.assertEqual(
                {key: CATALOG[key] for key in IDS[:2]}, entry["examples"]
            )
            difference.run({"root": self.root}, report["difference"])
            report = self.check(
                ["third"], [visibility.PRIVATE, visibility.PUBLIC]
            )
        self.assertEqual("checked", report["status"])
        self.assertEqual({IDS[0]: visibility.PRIVATE}, self.listed())

    def test_exactly_twenty_missing_datasets_can_be_confirmed(self):
        catalog = {
            f"00000000-0000-4000-8000-{n:012d}": str(n) for n in range(20)
        }
        with patch.object(
            watchdog, "catalog_datasets", return_value=datasets(catalog)
        ):
            report = self.check(["other"], [visibility.PRIVATE] * 20)
        self.assertEqual("checked", report["status"])
        self.assertEqual(
            dict.fromkeys(catalog, visibility.PRIVATE), self.listed()
        )

    def test_fractional_missing_limit_rounds_up(self):
        catalog = {
            f"00000000-0000-4000-8000-{n:012d}": str(n) for n in range(1001)
        }
        with patch.object(
            watchdog, "catalog_datasets", return_value=datasets(catalog)
        ):
            names = list(catalog.values())[21:]
            report = self.check(names, [visibility.PRIVATE] * 21)
        self.assertEqual("checked", report["status"])
        self.assertEqual(21, len(self.listed()))

    def test_unreadable_approvals_dont_keep_a_private_dataset(self):
        path = Path(self.root, difference.FILE)
        for content, mode in (
            (b"{}", 0o644),
            (b'{"k3s-refresh":', 0o600),
            (b'{"k3s-refresh":{}}', 0o600),
            (b"[" * 20_000 + b"]" * 20_000, 0o600),
        ):
            with self.subTest(content=content, mode=mode):
                self.configmap["data"][eligibility.FILE_NAME] = (
                    eligibility.encode(0, {}).decode()
                )
                path.write_bytes(content)
                path.chmod(mode)
                with self.assertLogs(level="WARNING") as logs:
                    report = self.check(
                        ["second", "third"], [visibility.PRIVATE]
                    )
                self.assertEqual("checked", report["status"])
                self.assertEqual({IDS[0]: visibility.PRIVATE}, self.listed())
                self.assertEqual(1, len(logs.output))

    def test_malformed_approvals_cannot_stop_or_waive_checks(self):
        path = Path(self.root, difference.FILE)
        name = "check-visibility"
        digest = difference.stop(
            self.root,
            name,
            "withdrawal_missing_limit",
            {IDS[0]: None},
            CATALOG,
        )
        difference.run({"root": self.root}, digest)
        original = json.loads(path.read_bytes())
        for changes in (
            {"accepted_until": 7},
            {"accepted_until": "never"},
            {"accepted_until": "2026-02-30T12:00:00+00:00"},
            {"states": {IDS[0]: []}},
            {"states": {IDS[0]: "invalid"}},
        ):
            with self.subTest(changes=changes):
                damaged = {name: original[name] | changes}
                path.write_text(json.dumps(damaged))
                with self.assertLogs(level="WARNING"):
                    self.assertEqual(set(), difference.accepted(self.root))
        original[name].update({"accepted_until": 7, "states": {IDS[0]: None}})
        path.write_text(json.dumps(original))
        report = self.check(["second", "third"], [visibility.PRIVATE])
        self.assertEqual("checked", report["status"])
        self.assertEqual({IDS[0]: visibility.PRIVATE}, self.listed())

    def test_manual_withdrawal_survives_check_until_restored(self):
        config = {"root": self.root}
        self.assertEqual(
            "withdrawn",
            watchdog.run(config, watchdog.WITHDRAW, IDS[0])["status"],
        )
        self.assertNotIn(eligibility.CHECKED_AT, self.configmap["data"])
        self.assertEqual(
            1, self.check(CATALOG.values(), [])["withdrawals"]["count"]
        )
        checked = self.configmap["data"][eligibility.CHECKED_AT]
        with patch.object(
            watchdog, "catalog_datasets", side_effect=ValueError
        ):
            item = watchdog.run(config, watchdog.RESTORE, IDS[0])
        self.assertEqual("restored", item["status"])
        self.assertEqual(0, item["withdrawals"]["count"])
        self.assertEqual(
            checked, self.configmap["data"][eligibility.CHECKED_AT]
        )

    def listed(self):
        raw = self.configmap["data"][eligibility.FILE_NAME].encode("ascii")
        return {
            key: entry["evidence"]
            for key, entry in eligibility.parse(raw).datasets.items()
        }

    def test_public_again_restores_automatic_entries_but_never_manual(self):
        clock = self.enterContext(patch.object(withdrawals.time, "time"))
        clock.return_value = 100
        watchdog.run({"root": self.root}, watchdog.WITHDRAW, IDS[0])
        self.check(["third"], [visibility.PRIVATE])
        self.assertEqual(
            {IDS[0]: "manual", IDS[1]: visibility.PRIVATE}, self.listed()
        )
        # Being listed again is not enough. The dataset itself must answer.
        with self.assertRaises(withdrawals.WithdrawalError):
            self.check(CATALOG.values(), [visibility.UNKNOWN])
        self.assertEqual({IDS[0], IDS[1]}, self.listed().keys())
        self.active["fetched_at"] = 200
        clock.return_value = 300
        # The one answer goes to the automatic entry.
        self.check(CATALOG.values(), [visibility.PUBLIC])
        self.assertEqual({IDS[0]: "manual"}, self.listed())

    def test_repeated_confirmation_keeps_the_list_and_download(self):
        clock = self.enterContext(patch.object(withdrawals.time, "time"))
        clock.return_value = 100
        self.check(["second", "third"], [visibility.PRIVATE])
        original = self.configmap["data"][eligibility.FILE_NAME]
        for clock.return_value in (200, 300, 400):
            self.check(["second", "third"], [visibility.PRIVATE])
            self.assertEqual(
                original, self.configmap["data"][eligibility.FILE_NAME]
            )

    def test_hidden_again_resets_the_time_needed_for_restoration(self):
        clock = self.enterContext(patch.object(withdrawals.time, "time"))
        clock.return_value = 100
        self.check(["second", "third"], [visibility.PRIVATE])
        self.active["fetched_at"] = 200
        clock.return_value = 300
        self.check(CATALOG.values(), [visibility.PRIVATE])
        clock.return_value = 400
        for fetched_at in (200, 300, 500, "invalid"):
            self.active["fetched_at"] = fetched_at
            report = self.check(CATALOG.values(), [visibility.PUBLIC])
            self.assertEqual(1, report["waiting_for_refresh"])
            self.assertEqual({IDS[0]: visibility.PRIVATE}, self.listed())
        self.active["fetched_at"] = clock.return_value
        restored = self.check(CATALOG.values(), [visibility.PUBLIC])
        self.assertEqual(0, restored["waiting_for_refresh"])
        self.assertEqual({}, self.listed())

    def test_manual_edits_preserve_other_datasets_latest_withdrawals(self):
        clock = self.enterContext(patch.object(withdrawals.time, "time"))
        clock.return_value = 100
        self.check(["second", "third"], [visibility.PRIVATE])
        self.active["fetched_at"] = 200
        clock.return_value = 300
        self.check(CATALOG.values(), [visibility.PRIVATE])
        config = {"root": self.root}
        clock.return_value = 400
        for action in (watchdog.WITHDRAW, watchdog.RESTORE):
            watchdog.run(config, action, IDS[1])
            report = self.check(CATALOG.values(), [visibility.PUBLIC])
            self.assertEqual(1, report["waiting_for_refresh"])
            self.assertEqual(visibility.PRIVATE, self.listed()[IDS[0]])
        self.active["fetched_at"] = 350
        self.check(CATALOG.values(), [visibility.PUBLIC])
        self.assertEqual({}, self.listed())

    def test_manual_decision_clears_the_waiting_report(self):
        self.check(["second", "third"], [visibility.PRIVATE])
        self.check(CATALOG.values(), [visibility.PUBLIC])
        watchdog.run({"root": self.root}, watchdog.WITHDRAW, IDS[0])
        self.assertEqual("", self.configmap["data"]["visibility_waiting"])
        self.assertEqual({IDS[0]: "manual"}, self.listed())

    def test_a_new_name_before_the_cursor_needs_its_own_check(self):
        with patch.object(withdrawals, "MAX_CONFIRMATIONS", 1):
            self.check(["third"], [visibility.PUBLIC])
            renamed = {**CATALOG, IDS[0]: "renamed"}
            with patch.object(
                watchdog, "catalog_datasets", return_value=datasets(renamed)
            ):
                self.check(["third"], [visibility.PRIVATE])
        self.assertEqual({IDS[0]: visibility.PRIVATE}, self.listed())

    def test_list_reports_public_datasets_waiting_without_checking_again(self):
        config = {"root": self.root}
        watchdog.run(config, watchdog.WITHDRAW, IDS[1])
        self.check(["second", "third"], [visibility.PRIVATE])
        raw = self.configmap["data"][eligibility.FILE_NAME]
        checked = self.check(CATALOG.values(), [visibility.PUBLIC])
        self.assertEqual(1, checked["waiting_for_refresh"])
        self.assertEqual(raw, self.configmap["data"][eligibility.FILE_NAME])
        self.calls.clear()
        with patch.object(visibility, "public_names") as source:
            code, output, errors = self.run_cli("list")
        self.assertEqual((0, ""), (code, errors))
        source.assert_not_called()
        self.assertEqual([], self.calls)
        self.write_file.assert_not_called()
        report = json.loads(output)
        self.assertEqual(1, report["waiting_for_refresh"])
        self.assertEqual(checked["message"], report["message"])
        self.assertEqual(
            {IDS[0]: "waiting_for_refresh", IDS[1]: "manual"},
            {key: row["reason"] for key, row in report["datasets"].items()},
        )
        self.check(["second", "third"], [visibility.PRIVATE])
        self.assertEqual(
            0, watchdog.run(config, "list")["waiting_for_refresh"]
        )

    def test_only_ids_in_the_older_catalog_wait(self):
        clock = self.enterContext(patch.object(withdrawals.time, "time"))
        clock.return_value = 100
        self.check(["third"], [visibility.PRIVATE, visibility.PRIVATE])
        self.active["fetched_at"] = 200
        clock.return_value = 300
        other = {"fetched_at": 100}
        with (
            patch.object(
                watchdog,
                "routed_inputs",
                return_value=watchdog.RoutedInputs(
                    self.active, "eligibility-fixture", other
                ),
            ),
            patch.object(
                watchdog,
                "catalog_datasets",
                side_effect=lambda slot: datasets(
                    CATALOG if slot is self.active else {IDS[0]: "old name"}
                ),
            ),
        ):
            self.check(CATALOG.values(), [visibility.PUBLIC] * 2)
            self.assertEqual({IDS[0]: visibility.PRIVATE}, self.listed())
            other["fetched_at"] = 101
            self.check(CATALOG.values(), [visibility.PUBLIC])
            self.assertEqual({}, self.listed())

    def test_unreadable_standby_only_blocks_restoration(self):
        clock = self.enterContext(patch.object(withdrawals.time, "time"))
        clock.return_value = 100
        self.check(["second", "third"], [visibility.PRIVATE])
        self.active["fetched_at"] = 200
        clock.return_value = 300
        other = {"fetched_at": 50}
        with (
            patch.object(
                watchdog,
                "routed_inputs",
                return_value=watchdog.RoutedInputs(
                    self.active, "eligibility-fixture", other
                ),
            ),
            patch.object(
                watchdog,
                "catalog_datasets",
                side_effect=[datasets(CATALOG), OSError],
            ),
        ):
            result = self.check(["first", "third"], ["private", "public"])
        self.assertEqual(1, result["waiting_for_refresh"])
        self.assertEqual({IDS[0]: "private", IDS[1]: "private"}, self.listed())

    def test_confirmations_are_bounded_per_check(self):
        with patch.object(withdrawals, "MAX_CONFIRMATIONS", 1):
            report = self.check(["first"], [visibility.NOT_FOUND])
        self.assertEqual("incomplete", report["status"])
        self.assertEqual("datasets_left", report["reason"])
        self.assertIn("Run the check again", report["next_step"])
        self.assertEqual({IDS[1]: visibility.NOT_FOUND}, self.listed())
        self.assertNotIn(eligibility.CHECKED_AT, self.configmap["data"])

    def test_incomplete_check_resumes_after_renamed_public_datasets(self):
        def state(key, _deadline):
            return visibility.PRIVATE if key == IDS[1] else visibility.PUBLIC

        with patch.object(withdrawals, "MAX_CONFIRMATIONS", 1):
            first = self.check(["third"], state)
            self.assertEqual("incomplete", first["status"])
            self.assertEqual("checked", self.check(["third"], state)["status"])
        self.assertEqual({IDS[1]: visibility.PRIVATE}, self.listed())

    def test_resume_rechecks_a_new_missing_name_before_the_cursor(self):
        with patch.object(withdrawals, "MAX_CONFIRMATIONS", 1):
            self.check(["first"], [visibility.PUBLIC])
            report = self.check(["another"], [visibility.PRIVATE])
        self.assertEqual("incomplete", report["status"])
        self.assertEqual({IDS[0]: visibility.PRIVATE}, self.listed())
        self.assertNotIn(eligibility.CHECKED_AT, self.configmap["data"])

    def test_resume_after_manual_changes_and_a_new_catalog(self):
        config = {"root": self.root}
        clock = self.enterContext(patch.object(withdrawals.time, "time"))
        clock.return_value = 100
        with patch.object(withdrawals, "MAX_CONFIRMATIONS", 1):
            watchdog.run(config, watchdog.WITHDRAW, IDS[0])
            self.check(["first"], [visibility.PUBLIC])
            watchdog.run(config, watchdog.WITHDRAW, IDS[1])
            watchdog.run(config, watchdog.RESTORE, IDS[0])
            self.enterContext(
                patch.object(
                    watchdog,
                    "catalog_datasets",
                    return_value=datasets({**CATALOG, IDS[0]: "renamed"}),
                )
            )
            report = self.check(["first"], [visibility.PRIVATE])
            self.assertEqual("incomplete", report["status"])
            self.assertEqual(
                {IDS[0]: visibility.PRIVATE, IDS[1]: "manual"}, self.listed()
            )
            self.active["fetched_at"] = 200
            clock.return_value = 300
            self.check(["first"], [visibility.PUBLIC])
            report = self.check(["first"], [visibility.PUBLIC])
        self.assertEqual("checked", report["status"])
        self.assertEqual({IDS[1]: "manual"}, self.listed())

    def test_every_confirmation_waits(self):
        self.check(["third"], [visibility.PUBLIC, visibility.PUBLIC])
        self.assertEqual([call(10)] * 2, self.sleep.call_args_list)

    def test_answers_before_the_time_limit_count(self):
        now = [0.0]

        def slow_answers():
            now[0] += visibility.REQUEST_SECONDS - 1
            yield visibility.NOT_FOUND
            self.fail("asked without time for an answer")

        def wait(seconds):
            now[0] += seconds

        self.sleep.side_effect = wait
        with (
            patch.object(withdrawals, "CHECK_SECONDS", 60),
            patch.object(
                withdrawals.time, "monotonic", side_effect=lambda: now[0]
            ),
        ):
            report = self.check(["third"], slow_answers())
        self.assertEqual("incomplete", report["status"])
        self.assertEqual({IDS[0]: visibility.NOT_FOUND}, self.listed())
        self.assertEqual(39, now[0])

    def test_entries_outside_the_catalog_stay_without_a_request(self):
        gone = "00000000-0000-4000-8000-000000000009"
        entry = {
            "evidence": visibility.NOT_FOUND,
            "observed_at": "2026-12-01T00:00:00Z",
        }
        self.configmap["data"][eligibility.FILE_NAME] = eligibility.encode(
            1, {gone: entry}
        ).decode()
        watchdog.run({"root": self.root}, watchdog.WITHDRAW, IDS[0])
        kept = {gone: visibility.NOT_FOUND, IDS[0]: "manual"}
        self.assertEqual("checked", self.check(CATALOG.values(), [])["status"])
        self.assertEqual(kept, self.listed())
        # The next nightly catalog has the dataset again.
        self.active["fetched_at"] = 1800000000
        self.enterContext(
            patch.object(withdrawals.time, "time", return_value=1800000001)
        )
        returned = {**CATALOG, gone: "fourth"}
        with patch.object(
            watchdog, "catalog_datasets", return_value=datasets(returned)
        ):
            self.check(returned.values(), [visibility.PUBLIC])
        self.assertEqual({IDS[0]: "manual"}, self.listed())

    def test_full_list_reports_both_failed_withdrawals(self):
        entries = {
            f"00000000-0000-4000-8000-{n:012d}": {
                "evidence": visibility.NOT_FOUND,
                "observed_at": "2026-12-01T00:00:00Z",
            }
            for n in range(3, 3 + eligibility.MAX_DATASETS)
        }
        next(iter(entries.values()))["evidence"] = "manual"
        data = self.configmap["data"]
        original = eligibility.encode(1, entries).decode()
        data[eligibility.FILE_NAME] = original
        with (
            patch.object(
                visibility, "public_names", return_value={"second", "third"}
            ),
            patch.object(
                visibility, "dataset_state", return_value=visibility.PRIVATE
            ),
        ):
            for args in (
                (watchdog.CHECK,),
                (watchdog.WITHDRAW, "--dataset-id", IDS[0]),
            ):
                with self.subTest(args=args):
                    code, _, errors = self.run_cli(*args)
                    self.assertEqual(1, code)
                    report = json.loads(
                        errors.splitlines()[0].removeprefix("<3>")
                    )
                    self.assertEqual("withdrawal_list_full", report["reason"])
        self.assertEqual([], self.calls)
        self.assertEqual(original, data[eligibility.FILE_NAME])
        # One restoration makes room for exactly one withdrawal.
        key = next(iter(entries))
        self.run_cli(watchdog.RESTORE, "--dataset-id", key)
        code, output, _ = self.run_cli(
            watchdog.WITHDRAW, "--dataset-id", IDS[0]
        )
        self.assertEqual(0, code)
        self.assertEqual(
            eligibility.MAX_DATASETS,
            json.loads(output)["withdrawals"]["count"],
        )

    def test_invalid_manual_requests_change_nothing(self):
        config = {"root": self.root}
        watchdog.run(config, watchdog.WITHDRAW, IDS[0])
        self.calls.clear()
        for command, dataset_id, code in (
            (watchdog.WITHDRAW, "not-an-id", "dataset_invalid"),
            (watchdog.WITHDRAW, "A" + IDS[0][1:], "dataset_invalid"),
            (watchdog.WITHDRAW, IDS[0][:-1] + "9", "dataset_unknown"),
            (watchdog.WITHDRAW, IDS[0], "already_manual"),
            (watchdog.RESTORE, IDS[1], "not_listed"),
        ):
            with (
                self.subTest(code=code),
                self.assertRaisesRegex(
                    withdrawals.WithdrawalError, "^withdrawal_" + code + "$"
                ),
            ):
                watchdog.run(config, command, dataset_id)
        self.assertEqual([], self.calls)

    def test_outdated_patch_cannot_replace_a_concurrent_update(self):
        earlier = {"metadata": self.configmap["metadata"].copy()}
        self.configmap["metadata"]["resourceVersion"] = "13"
        with self.assertRaises(subprocess.CalledProcessError):
            watchdog.publish(
                self.cluster, earlier, eligibility.EMPTY, {}, checked_at=123
            )
        self.assertNotIn(eligibility.CHECKED_AT, self.configmap["data"])

    def test_generation_keeps_the_live_eligibility_configmap(self):
        volumes = [
            {"name": "catalog-bundle", "persistentVolumeClaim": {}},
            {"name": "query-binding", "configMap": {"name": "old-binding"}},
            {"name": "query-credentials", "secret": {}},
            {
                "name": "eligibility",
                "configMap": {"name": "eligibility-fixture"},
            },
        ]
        template = {
            "metadata": {"labels": {}},
            "spec": {
                "containers": [{"env": [], "volumeMounts": []}],
                "volumes": volumes,
            },
        }
        cluster = SimpleNamespace(
            get=lambda *_: {
                "spec": {"selector": {"matchLabels": {}}, "template": template}
            },
            create=lambda *_args, **_kwargs: None,
            call=lambda *_args, **_kwargs: None,
            probe=lambda *_args: None,
            target=lambda *_args: ("uid", "192.0.2.1"),
            key="fixture-key",
        )
        candidate.deploy(
            cluster,
            "new-catalog",
            {"slot": "seed"},
            {"slot": "new", "bundle_id": "fixture"},
            {},
            "fixture-password",
        )
        self.assertEqual(
            "eligibility-fixture", volumes[3]["configMap"]["name"]
        )
        self.assertEqual(
            "conversation-api-new", volumes[1]["configMap"]["name"]
        )


# What kubectl prints, from a server that refuses each request.
REFUSED = "The connection to the server 127.0.0.1:6443 was refused - did you"
UNREACHABLE = "Unable to connect to the server: dial tcp 127.0.0.1:6443: "
LOGGED_OUT = "error: You must be logged in to the server (Unauthorized)"
EXPIRED = "Unable to connect to the server: x509: certificate has expired"
NO_FILE = "error: stat /fixture/kubeconfig: no such file or directory"
FORBIDDEN = "Error from server (Forbidden): unknown"
# The answer names the user, and a name can look like another cause.
FORBIDDEN_NAME = FORBIDDEN + ' User "x509:fixture" cannot get services'
NOT_FOUND = "Error from server (NotFound): the server could not find it"


@pytest.fixture
def withdraw(tmp_path, monkeypatch, capsys):
    """Return a function that breaks one thing and runs the command."""
    monkeypatch.setattr(status, "STATUS_FILE", tmp_path / "last-run.json")
    root, tools = tmp_path / "root", tmp_path / "bin"
    root.mkdir(mode=0o700)
    tools.mkdir()
    key, config = tmp_path / "key", tmp_path / "config.json"
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")

    def run(
        answer="", *, record=None, missing=None, dataset_id=IDS[0], **settings
    ):
        key.write_text("a" * 64)
        key.chmod(0o600)
        files = {"root": str(root), "api_key": str(key), "kubeconfig": "k"}
        config.write_text(json.dumps({"seed": {}} | files | settings))
        if record is not None:
            (root / journal.STATE).write_text(json.dumps(record))
            (root / journal.STATE).chmod(0o600)
        kubectl = tools / "kubectl"
        kubectl.write_text(f"#!/bin/sh\necho '{answer}' >&2\nexit 1\n")
        kubectl.chmod(0o700)
        if missing:
            (tmp_path / missing).unlink()
        arguments = [str(config), watchdog.WITHDRAW]
        arguments += ["--dataset-id", dataset_id]
        monkeypatch.setattr(sys, "argv", ["withdrawals", *arguments])
        assert watchdog.main() == 1
        line, *others = capsys.readouterr().err.splitlines()
        message, *remaining = others
        assert message
        assert all(
            "k3s_refresh_catalog_file_failed" in row for row in remaining
        )
        return json.loads(line.removeprefix("<3>"))

    return run


@pytest.mark.parametrize(
    ("broken", "stage", "cause"),
    [
        ({"missing": "config.json"}, "config", "settings_unreadable"),
        ({"root": None}, "config", "settings_unreadable"),
        (
            {"root": None, "dataset_id": "wrong"},
            "config",
            "settings_unreadable",
        ),
        ({"root": "/fixture"}, "initialize", "refresh_root_unusable"),
        ({"root": __file__}, "initialize", "refresh_root_unusable"),
        ({"missing": "key"}, "read_key", "api_key_unreadable"),
        ({"record": {"pending": {}}}, "verify_active", "slot_pending"),
        ({"record": {}}, "verify_active", "site_differs_from_record"),
        ({"answer": REFUSED}, "verify_active", "kubernetes_unreachable"),
        ({"answer": UNREACHABLE}, "verify_active", "kubernetes_unreachable"),
        ({"answer": LOGGED_OUT}, "verify_active", "kubeconfig_unusable"),
        ({"answer": EXPIRED}, "verify_active", "kubeconfig_unusable"),
        ({"answer": NO_FILE}, "verify_active", "kubeconfig_unusable"),
        ({"answer": FORBIDDEN}, "verify_active", "kubernetes_right_missing"),
        (
            {"answer": FORBIDDEN_NAME},
            "verify_active",
            "kubernetes_right_missing",
        ),
        ({"answer": NOT_FOUND}, "verify_active", "kubectl_failed"),
        ({"missing": "bin/kubectl"}, "verify_active", "kubectl_failed"),
    ],
)
def test_a_failed_withdrawal_names_its_cause(withdraw, broken, stage, cause):
    report = withdraw(**broken)
    assert (report["status"], report["reason"]) == (
        "failed",
        "k3s_visibility_blocked",
    )
    assert (report["stage"], report["cause"]) == (stage, cause)
    page = "withdraw-a-dataset.md#if-it-cant-be-taken-out"
    assert page in report["next_step"]
    assert report["next_step"].startswith(
        "The program stopped before its end, so the site may still use an "
        "older list of withdrawn datasets. "
        f"{refresh_policy._VISIBILITY[cause]} "
    )
    if cause == "settings_unreadable":
        assert "refresh-settings.json" in report["next_step"]
    if cause == "site_differs_from_record":
        assert "refresh.json" in report["next_step"]


def test_a_damaged_catalog_is_a_cause_too(withdraw, tmp_path, monkeypatch):
    active = {
        "bundle_path": str(tmp_path / "bundle"),
        "bundle_id": "fixture",
        "manifest": "0" * 64,
    }
    Path(active["bundle_path"]).mkdir()
    listed = {eligibility.FILE_NAME: eligibility.encode(0, {}).decode()}
    monkeypatch.setattr(
        watchdog,
        "routed_inputs",
        lambda *_, **kw: watchdog.RoutedInputs(active, "list"),
    )
    monkeypatch.setattr(
        refresh_cluster.Cluster, "get", lambda *_: {"data": listed}
    )
    older = refresh_export.offered(tmp_path / "root")
    older.parent.mkdir(parents=True)
    older.touch()
    report = withdraw()
    assert (report["stage"], report["cause"]) == (
        "read_catalog",
        "catalog_unreadable",
    )
    # Nobody knows whether it fits the catalog, so nobody can download it.
    assert not older.exists()


def test_a_stale_switch_refuses_the_check(monkeypatch):
    service = {
        "metadata": {"uid": "one", "annotations": {journal.SWITCH: "new"}},
        "spec": {"selector": {journal.SLOT: "first"}},
    }
    cluster = Mock()
    cluster.service.return_value = service
    cluster.endpoints.return_value = [cluster.target.return_value]
    cluster.version.return_value = {"catalog_manifest_sha256": "a" * 64}
    cluster.get.return_value = {"spec": {}}
    state = {
        "service_uid": "one",
        "active": {"slot": "first", "manifest": "a" * 64},
        "catalog_switch": {"slot": "first", "id": "old"},
    }
    monkeypatch.setattr(journal, "read_record", lambda _: state)
    monkeypatch.setattr(watchdog, "withdrawal_list", lambda _: "list")
    with pytest.raises(journal.RefreshStateError):
        watchdog.routed_inputs(cluster, {}, 0, command=watchdog.CHECK)


def test_the_handbook_has_an_answer_for_each_cause():
    causes = {*watchdog.CAUSES.values(), "slot_pending", "kubectl_failed"}
    causes |= {cause for _, cause in watchdog.KUBECTL_CAUSES}
    page = PAGES / "withdraw-a-dataset.md"
    row = re.compile(
        r"^\| `(\w+)` \| \w[^|]+ \| [\w\[`][^|]+ \|$", re.MULTILINE
    )
    assert causes - set(row.findall(page.read_text())) == set()


def test_a_recovery_has_an_answer_for_each_result_of_the_check():
    results = {*watchdog.INCOMPLETE, "anomaly", "skipped", "failed"}
    for page in ("recovery.md", "recovery.zh-TW.md"):
        text = (PAGES / page).read_text()
        rows = re.findall(r"^\| (`.+?) \| \S[^|]+ \|$", text, re.MULTILINE)
        named = re.findall(r"`(\w+)`", " ".join(rows))
        assert results - {*named} == set(), page
