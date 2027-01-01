"""The check before a night changes nothing, and says what is wrong."""

import json
from datetime import timedelta
from unittest.mock import patch

from depositarai import private_io
from depositarai.operations.deployment import certificate_check
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import record
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.metadata_sync import sync
from depositarai.operations.shared import openssl
from tests.support.handbook import refresh_options

from .stand_in_site import (
    REVISION,
    STARTED,
    RefreshFixture,
)


class PreflightTests(RefreshFixture):
    def test_read_only_preflight_does_not_start_a_refresh(self):
        options = refresh_options(
            "nightly-refresh.md", "Check it without running it", "k3s-refresh"
        )
        code, report = self.run_cli(*options)
        self.assertEqual(0, code)
        self.assertEqual("ready", report["status"])
        self.assertEqual(
            report["live"],
            {
                "slot": "seed",
                "revision": REVISION,
                "catalog_day": None,
                "index": self.seed.index,
            },
        )
        self.assertIsNone(report["last_refresh"])
        self.assertEqual(
            report["kubeconfig"], {"code": "refresh_token_expiry_unknown"}
        )
        self.assertFalse((self.root / record.STATE).exists())
        self.assertEqual([], self.patches)
        self.tls_check.assert_called_once_with(self.cluster, self.cfg)
        self.preflight_client.request.assert_called_once_with(
            "GET", f"/{self.seed.index}/_mapping"
        )

    def test_preflight_says_that_the_settings_turn_the_refresh_off(self):
        # install writes none of these for a site without a refresh.
        for name in ("embedding", "ca", "admin_password"):
            self.cfg.pop(name)
        code, report = self.run_cli("--preflight")
        self.assertEqual((1, "failed"), (code, report["status"]))
        self.assertEqual("refresh_disabled", report["reason"])
        self.assertIn("#see-what-is-running", report["next_step"])

    def test_interrupted_night_supersedes_the_last_success_in_preflight(self):
        self.set_window()
        self.run_cli("--record-scheduled-result")
        success = refresh_status.last_refresh()["last_success_at"]
        self.set_window(day=16)
        with private_io.locked_directory(self.root):
            self.assertEqual(
                "product_operation_busy",
                self.run_cli("--record-scheduled-result")[1]["reason"],
            )
        with (
            patch.object(sync, "sync", side_effect=SystemExit),
            self.assertRaises(SystemExit),
        ):
            self.run_cli("--record-scheduled-result")
        self.set_window(day=16, minute=4)
        self.run_cli("--record-scheduled-result")
        self.set_window(day=16)
        for _ in range(2):
            last = self.run_cli("--preflight")[1]["last_refresh"]
            self.assertEqual("interrupted", last["status"])
            self.assertEqual("2026-12-16", last["started_on"])
            self.assertEqual(success, last["last_success_at"])
            self.assertEqual(
                "already_started",
                self.run_cli("--record-scheduled-result")[1]["reason"],
            )
        self.set_window(day=17)
        self.run_cli("--record-scheduled-result")
        self.assertEqual(
            "unchanged",
            self.run_cli("--preflight")[1]["last_refresh"]["status"],
        )

    def test_manual_night_does_not_replace_the_last_scheduled_result(self):
        self.set_window()
        self.run_cli("--record-scheduled-result")
        last = refresh_status.last_refresh()
        self.set_window(day=16)
        self.run_cli()
        self.assertEqual(last, self.run_cli("--preflight")[1]["last_refresh"])

    def test_preflight_reports_the_catalog_after_an_unchanged_night(self):
        with patch(
            "depositarai.operations.metadata_sync.scan_pair.operator_time",
            return_value=STARTED.timestamp(),
        ):
            self.assertEqual("refreshed", self.run_window()["status"])
        active = self.state()["active"]
        self.assertEqual(active["catalog_day"], STARTED.date().isoformat())
        self.set_window(day=16)
        self.assertEqual(
            "unchanged", self.run_cli("--record-scheduled-result")[1]["status"]
        )
        last = json.loads((self.root / "last-run.json").read_bytes())
        code, report = self.run_cli("--preflight")
        self.assertEqual(0, code)
        self.assertEqual(
            last.pop("attempt"), self.state()["scheduled_attempt"]
        )
        self.assertEqual(report["last_refresh"], last)
        self.assertEqual(
            report["live"],
            {
                "slot": self.routed,
                "revision": REVISION,
                "catalog_day": active["catalog_day"],
                "index": refresh_preflight.catalog_index_name(active),
            },
        )
        self.assertNotEqual(report["live"]["catalog_day"], self.state()["day"])

    def test_preflight_reads_the_current_copy_even_without_a_nightly_run(self):
        self.set_window()
        with (
            patch.object(refresh_cluster, "datetime", self.clock),
            patch.object(
                openssl, "expiry", return_value=self.wall + timedelta(days=30)
            ),
            patch.object(openssl, "certificates", return_value=[b"leaf"]),
        ):
            code, report = self.run_cli("--preflight", client=b"bGVhZg==")
        self.assertEqual(code, 0)
        self.assertEqual(
            report["kubeconfig"],
            {
                "code": "refresh_certificate_expiring",
                "days_left": 30,
            },
        )

    def test_scheduled_refresh_refuses_before_writing_a_journal(self):
        self.set_window()
        report = {
            "status": "blocked",
            "findings": [{"source": "ca", "code": "certificate_refused"}],
        }
        self.tls_check.side_effect = certificate_check.CertificateRefusalError(
            report
        )
        self.assertEqual(
            (1, {**report, "idle_api": "skipped"}), self.run_cli()
        )
        self.assertFalse((self.root / record.STATE).exists())
        self.assertEqual([], self.patches)
