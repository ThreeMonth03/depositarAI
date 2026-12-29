"""When a refresh starts, and what it checks before it asks the source."""

import json
import subprocess
from datetime import timedelta
from unittest.mock import patch

from depositarai import private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.catalog import (
    reuse,
    transport,
)
from depositarai.operations.deployment.refresh import record
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.metadata_sync import sync
from depositarai.operations.shared import source_identity

from .stand_in_site import (
    EXTENT_A,
    REVISION,
    RefreshFixture,
)


class RunTests(RefreshFixture):
    def test_an_unreachable_index_is_not_a_mismatch(self):
        self.extent(EXTENT_A)
        self.set_window()
        failure = transport.TransportError(
            "catalog_transport_peer_invalid", transport="refused"
        )
        with patch.object(
            reuse, "verify_stored_inventory", side_effect=failure
        ):
            code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "failed"), (code, result["status"]))
        self.assertEqual("TransportError", result["exception"])
        self.assertEqual("verify_inventory", result["stage"])
        self.assertNotIn("recovery.md", result.get("next_step", ""))

    def test_a_quiet_night_rejects_a_hole_or_wrong_digest(self):
        self.extent(EXTENT_A)
        self.set_window()
        result = self.run_scheduled(0, "unchanged")
        active = self.state()["active"]
        last = json.loads((self.root / "last-run.json").read_bytes())
        key = self.rows[-1]["id"]
        self.seed.documents[key]["depositar_document_sha256"] = "0" * 64
        for day in (16, 17):
            self.set_window(day)
            result = self.run_scheduled(1, "failed")
            self.assertEqual("refresh_index_mismatch", result["reason"])
            self.assertIn("next_step", result)
            self.assertEqual(active, self.state()["active"])
            status = json.loads((self.root / "last-run.json").read_bytes())
            self.assertEqual(
                last["last_success_at"], status["last_success_at"]
            )
            self.assertFalse(self.patches)
            self.seed.documents.pop(key, None)

    def test_refresh_validates_the_active_catalog_once_before_sync(self):
        active = self.cfg["seed"]["manifest"]
        self.extent(EXTENT_A)
        self.rows[0]["internal_note"] = "new"

        def active_reads():
            return [
                call
                for call in load.call_args_list
                if call.kwargs["expected_manifest_sha256"] == active
            ]

        def check_baseline(*args, **kwargs):
            self.assertEqual(len(active_reads()), 1)
            return self.sync_bundle(*args, **kwargs)

        with (
            patch.object(
                CatalogBundle, "load", wraps=CatalogBundle.load
            ) as load,
            patch.object(sync, "sync", side_effect=check_baseline) as run,
        ):
            result = self.run_window()
        run.assert_called_once()
        self.assertEqual(len(active_reads()), 1)
        self.assertEqual(result["status"], "unchanged")

    def test_stale_checkout_or_late_lock_cannot_start_a_refresh(self):
        self.set_window()
        self.cfg["seed"]["revision"] = "2" * 40
        with self.assertRaisesRegex(ValueError, "revision_mismatch"):
            refresh.run(self.cfg)
        self.cfg["seed"]["revision"] = REVISION
        self.clock.now.side_effect = [
            self.wall,
            self.wall + timedelta(minutes=2),
        ]
        with self.assertRaisesRegex(
            ValueError, "start_window_missed_after_lock"
        ):
            refresh.run(self.cfg)
        self.assertFalse((self.root / record.STATE).exists())

    def test_bad_file_limit_names_the_setting_in_the_public_report(self):
        self.set_window()
        self.cfg["files"]["per_night"] = "private-value"
        code, report = self.run_cli("--record-scheduled-result")
        self.assertEqual(1, code)
        self.assertEqual(
            "k3s_refresh_file_limit_invalid", report["error_code"]
        )
        self.assertIn("files.per_night", report["next_step"])
        self.assertIn("0 or more", report["next_step"])
        public = (self.root / "last-run.json").read_text()
        self.assertEqual(report["next_step"], json.loads(public)["next_step"])
        self.assertNotIn("private-value", public + json.dumps(report))
        self.assertFalse(self.patches)

    def test_a_wrong_start_stops_first_and_keeps_the_download(self):
        self.set_window()
        self.run_scheduled(0, "refreshed")
        offered = self.downloaded()
        self.cfg["start"] = "07:15"
        for mode in ("--preflight", "--record-scheduled-result"):
            code, report = self.run_cli(mode)
            self.assertEqual(1, code)
            self.assertEqual("k3s_refresh_start_invalid", report["error_code"])
            self.assertIn("refresh.start", report["next_step"])
        public = (self.root / "last-run.json").read_text()
        self.assertEqual(report["next_step"], json.loads(public)["next_step"])
        self.assertEqual(offered, self.downloaded())

    def test_missing_program_is_not_a_missing_catalog(self):
        self.set_window()
        with (
            patch.object(self.cluster, "call", self.cluster_call),
            patch.object(
                subprocess, "run", side_effect=FileNotFoundError("kubectl")
            ),
        ):
            code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("get", report["kubectl_subcommand"])
        self.assertNotEqual(
            "k3s_refresh_catalog_unreadable", report.get("error_code")
        )
        with patch.object(
            source_identity,
            "require_clean_revision",
            side_effect=FileNotFoundError("git"),
        ):
            code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertNotEqual(
            "k3s_refresh_catalog_unreadable", report.get("error_code")
        )

    def test_missing_bundle_stops_before_the_source_and_names_the_copy(self):
        self.set_window()
        self.cfg["seed"]["bundle_path"] = str(self.root / "missing")
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertIn("catalog", report["next_step"])
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assert_no_journal_or_switch()

    def test_wrong_checkout_identifies_both_revisions_before_sync(self):
        self.set_window()
        self.cfg["seed"]["revision"] = "private-value"
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("k3s_refresh_revision_mismatch", report["error_code"])
        self.assertIn("checkout", report["next_step"])
        self.assertIn("active catalog", report["next_step"])
        self.assertNotIn("private-value", json.dumps(report))
        self.assert_no_journal_or_switch()

    def test_admission_and_the_lock_recheck_use_the_configured_start(self):
        self.set_window()
        self.cfg["start"] = "00:30"
        self.assertEqual(
            "outside_start_window", refresh.run(self.cfg)["reason"]
        )
        self.wall = self.wall.replace(hour=0, minute=30)
        self.clock.now.side_effect = [
            self.wall,
            self.wall + timedelta(minutes=2),
            self.wall + timedelta(minutes=2),
        ]
        report = self.run_scheduled(1, "failed")
        self.assertEqual("start_window_missed_after_lock", report["reason"])
        self.assert_no_journal_or_switch()

    def test_a_night_with_another_start_switches_and_records_its_day(self):
        self.cfg["start"] = "00:30"
        self.set_window()
        self.run_scheduled(0, "refreshed")
        self.assertEqual("01:40", self.wall.strftime("%H:%M"))
        self.assertEqual("2026-12-15", self.state()["scheduled_day"])
        self.assertEqual("2026-12-15", self.state()["day"])
        self.assertTrue(self.downloaded())
        self.assertEqual("already_started", self.run_window()["reason"])

    def test_window_closed_after_lock_has_its_own_scheduled_reason(self):
        self.set_window()
        self.clock.now.side_effect = [
            self.wall,
            self.wall + timedelta(minutes=2),
            self.wall + timedelta(minutes=2),
        ]
        report = self.run_scheduled(1, "failed")
        self.assertEqual("start_window_missed_after_lock", report["reason"])
        public = json.loads((self.root / "last-run.json").read_bytes())
        self.assertEqual(report["reason"], public["reason"])
        self.assert_no_journal_or_switch()

    def test_late_start_leaves_seed_and_state_untouched(self):
        self.assertEqual(
            {"status": "skipped", "reason": "outside_start_window"},
            self.run_window(minute=2),
        )
        self.assertFalse((self.root / record.STATE).exists())
        self.assertEqual("seed", self.routed)
        self.assertEqual([], self.probes)
        self.assertEqual([], self.seed.calls)

    def test_late_scheduled_start_fails_but_manual_start_skips(self):
        self.set_window(minute=2)
        for args, code, status in (
            (("--record-scheduled-result",), 1, "failed"),
            ((), 0, "skipped"),
        ):
            with self.subTest(args=args):
                expected = {
                    "status": status,
                    "reason": "outside_start_window",
                    "idle_api": "skipped",
                }
                if args:
                    expected["kubeconfig"] = {
                        "code": "refresh_token_expiry_unknown"
                    }
                self.assertEqual((code, expected), self.run_cli(*args))
        self.assertFalse((self.root / record.STATE).exists())

    def test_busy_lock_uses_shared_cli_skip_receipt(self):
        self.set_window()
        with private_io.locked_directory(self.root):
            code, result = self.run_cli()
            scheduled = self.run_cli("--record-scheduled-result")
        self.assertEqual(0, code)
        self.assertEqual(
            {
                "schema_version": 1,
                "status": "skipped",
                "reason": "product_operation_busy",
                "idle_api": "skipped",
            },
            result,
        )
        self.assertEqual(
            (
                1,
                {
                    **result,
                    "status": "failed",
                    "kubeconfig": {"code": "refresh_token_expiry_unknown"},
                },
            ),
            scheduled,
        )
        self.assertEqual([], self.probes)
        self.assertFalse((self.root / record.STATE).exists())

    def test_duplicate_window_leaves_the_promoted_release_in_place(self):
        first = self.run_window()
        state_path = self.root / record.STATE
        recorded = state_path.read_bytes()
        calls = (list(self.patches), list(self.probes))
        self.assertEqual("refreshed", first["status"])
        self.assertEqual(
            {"status": "skipped", "reason": "already_started"},
            self.run_window(),
        )
        self.assertEqual(recorded, state_path.read_bytes())
        self.assertEqual(calls, (self.patches, self.probes))
