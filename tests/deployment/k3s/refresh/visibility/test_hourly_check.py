"""The hourly check finds the datasets that are no longer public."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock, call, patch

import pytest

from depositarai import eligibility, private_io
from depositarai.operations import withdrawals
from depositarai.operations.deployment.refresh import difference
from depositarai.operations.deployment.refresh import record as journal
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.metadata_sync import visibility

from .stand_in_list import (
    CATALOG,
    IDS,
    VisibilityFixture,
    datasets,
)


class HourlyCheckTests(VisibilityFixture):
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

    def test_a_new_name_before_the_cursor_needs_its_own_check(self):
        with patch.object(withdrawals, "MAX_CONFIRMATIONS", 1):
            self.check(["third"], [visibility.PUBLIC])
            renamed = {**CATALOG, IDS[0]: "renamed"}
            with patch.object(
                watchdog, "catalog_datasets", return_value=datasets(renamed)
            ):
                self.check(["third"], [visibility.PRIVATE])
        self.assertEqual({IDS[0]: visibility.PRIVATE}, self.listed())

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

    def test_a_programming_error_reading_the_standby_stops_the_check(self):
        self.check(["second", "third"], [visibility.PRIVATE])
        self.calls.clear()
        route = watchdog.RoutedInputs(
            self.active, "eligibility-fixture", {"fetched_at": 50}
        )
        with (
            patch.object(watchdog, "routed_inputs", return_value=route),
            patch.object(
                watchdog,
                "catalog_datasets",
                side_effect=[datasets(CATALOG), RuntimeError],
            ),
            self.assertRaises(RuntimeError),
        ):
            self.check(CATALOG.values(), [visibility.PUBLIC])
        self.assertEqual([], self.calls)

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
