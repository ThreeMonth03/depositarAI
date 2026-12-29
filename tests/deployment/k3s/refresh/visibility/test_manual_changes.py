"""An operator withdraws a dataset, and puts it back."""

import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from depositarai import eligibility
from depositarai.operations import withdrawals
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.metadata_sync import visibility
from tests.support.handbook import refresh_options

from .stand_in_list import (
    CATALOG,
    IDS,
    VisibilityFixture,
    datasets,
)


class ManualChangeTests(VisibilityFixture):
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

    def test_an_inaccessible_download_folder_blocks_the_withdrawal(self):
        self.existing_download()
        with (
            patch.object(
                watchdog.private_io,
                "open_directory_path",
                side_effect=PermissionError,
            ),
            self.assertRaises(PermissionError),
        ):
            watchdog.run({"root": self.root}, watchdog.WITHDRAW, IDS[0])
        self.assertEqual([], self.calls)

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
