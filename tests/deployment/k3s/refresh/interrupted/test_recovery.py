"""A run that ended early leaves a journal. The next run follows it."""

import json
from pathlib import Path
from unittest.mock import DEFAULT, Mock, patch

from depositarai import eligibility
from depositarai.operations.deployment.install import nightly
from depositarai.operations.deployment.install import (
    recovery as install_recovery,
)
from depositarai.operations.deployment.refresh import (
    candidate as refresh_candidate,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import (
    record,
    recovery,
)
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.serialization import canonical_json
from tests.deployment.k3s.refresh.stand_in_site import (
    EXTENT_A,
    EXTENT_B,
    SEED_POD_IP,
    RefreshFixture,
)


class RecoveryTests(RefreshFixture):
    def test_manual_recovery_before_the_first_night(self):
        self.set_window()
        for flag in ("--rollback", "--resume", "--use-previous"):
            with self.subTest(flag=flag):
                code, report = self.run_cli(flag)
                self.assertEqual(1, code)
                self.assertEqual("no_previous_catalog", report["reason"])
        self.assertFalse((self.root / record.STATE).exists())
        self.assertFalse(self.patches)

    def test_install_and_hourly_check_after_a_lost_return(self):
        self.run_window()
        self.assertEqual(0, self.run_cli("--use-previous")[0])
        self.assertEqual("seed", self.routed)
        journal = self.root / record.STATE
        journal.unlink()
        self.set_window(day=16)
        code, report = self.run_cli()
        self.assertEqual(1, code)
        missing = "k3s_refresh_journal_missing"
        self.assertEqual(missing, report["error_code"])
        service = self.cluster.get("service", record.API)
        with self.subTest("recovery"):
            with (
                patch.object(install_recovery, "_get", return_value=service),
                self.assertRaisesRegex(record.RefreshStateError, missing),
            ):
                install_recovery._recovery([{"status": "deployed"}], False)
        with self.subTest("hourly"):
            with self.assertRaisesRegex(
                record.RefreshStateError, missing
            ) as error:
                self.check_public()
            blocked = watchdog.blocked(error.exception, "verify_active")
            self.assertEqual(missing, blocked["error_code"])
            self.assertEqual(report["next_step"], blocked["next_step"])
        seed = self.cfg["seed"]
        image = self.cfg["embedding"]
        with (
            self.subTest("start"),
            patch.object(nightly, "get", return_value=canonical_json(service)),
            patch.object(
                nightly.catalog, "read", return_value={"embedding": image}
            ),
            patch.object(nightly.inputs, "write"),
            patch.object(nightly.units, "switch_timers"),
            patch.object(
                nightly.subprocess, "run", return_value=Mock(returncode=0)
            ),
            self.assertRaisesRegex(record.RefreshStateError, missing),
        ):
            nightly._start(self.root, "fixture", seed, {})
        self.assertFalse(journal.exists())

    def test_a_different_service_cannot_inherit_the_journal(self):
        self.run_window()
        service = self.cluster.get("service", record.API)
        service["metadata"]["uid"] = "replacement"
        with patch.object(self.cluster, "get", return_value=service):
            code, report = self.run_cli("--resume")
        self.assertEqual(1, code)
        self.assertEqual(
            "k3s_refresh_journal_mismatch", report.get("error_code")
        )

    def test_recovery_on_the_same_slot_can_leave_a_stale_switch(self):
        self.extent(EXTENT_A)
        self.run_window()
        path = self.root / record.STATE
        old = path.read_bytes()
        self.extent(EXTENT_B)
        # A recovery can save the day and candidate but leave the switch
        # from the earlier night in place.
        with patch.object(
            self.cluster, "verify_route", wraps=self.cluster.verify_route
        ) as verify:
            verify.side_effect = [DEFAULT, TimeoutError, DEFAULT]
            with self.assertRaises(TimeoutError):
                self.run_window(day=16)
        recovered = self.state()
        self.assertEqual(json.loads(old)["active"], recovered["active"])
        self.assertNotEqual(
            json.loads(old)["catalog_switch"]["id"],
            self.annotations[record.SWITCH],
        )
        path.write_bytes(old)
        self.set_window(day=17)
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("k3s_refresh_journal_mismatch", report["error_code"])
        recovered["catalog_switch"] = json.loads(old)["catalog_switch"]
        path.write_bytes(canonical_json(recovered))
        self.assertEqual("checked", self.check_public()["status"])
        self.assertEqual("refreshed", self.run_cli()[1]["status"])

    def test_rollback_can_clear_pending_without_updating_the_switch(self):
        self.reject_routed = True
        with (
            patch.object(recovery, "recover", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.run_window()
        pending = self.state()
        self.assertEqual(
            "rolled_back", self.run_window(rollback=True)["status"]
        )
        recovered = self.state()
        self.assertEqual(pending["day"], recovered["day"])
        recovered["catalog_switch"] = pending["catalog_switch"]
        (self.root / record.STATE).write_bytes(canonical_json(recovered))
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])

    def test_lost_journal_after_return_cannot_forget_the_rejection(self):
        self.extent(EXTENT_A)
        self.run_window()
        journal = self.root / record.STATE
        old = journal.read_bytes()
        self.extent(EXTENT_B)
        self.run_window(day=16)
        self.assertEqual(0, self.run_cli("--use-previous")[0])
        self.assertEqual("seed", self.routed)
        self.set_window(day=23)
        for saved in (None, old):
            with self.subTest(backup=saved is not None):
                journal.unlink(missing_ok=True)
                if saved:
                    journal.write_bytes(saved)
                    journal.chmod(0o600)
                self.patches.clear()
                for args in (("--resume",), ("--record-scheduled-result",)):
                    code, report = self.run_cli(*args)
                    self.assertEqual(1, code)
                    self.assertIn("refresh.json", report["next_step"])
                    self.assertFalse(self.patches)
                self.assertEqual("seed", self.routed)
                self.assertEqual(saved is not None, journal.exists())

    def test_refresh_accepts_a_journal_without_a_current_switch(self):
        self.extent(EXTENT_A)
        self.run_window()
        prior_switch = {"slot": "seed", "id": "an-earlier-switch"}
        for day, extent, switch_fields in (
            (16, EXTENT_B, {}),
            (17, EXTENT_A, {"catalog_switch": prior_switch}),
        ):
            with self.subTest(switch_fields=switch_fields):
                state = self.state()
                del state["catalog_switch"]
                (self.root / record.STATE).write_bytes(
                    canonical_json({**state, **switch_fields})
                )
                self.extent(extent)
                self.run_window(day=day)
                switch = self.state()["catalog_switch"]
                self.assertEqual(self.routed, switch["slot"])
                self.assertNotEqual(state["active"]["slot"], self.routed)

    def test_resume_keeps_the_hold_when_the_active_catalog_is_missing(self):
        self.run_window()
        self.assertEqual(0, self.run_cli("--use-previous")[0])
        state = self.state()
        bundle = Path(state["active"]["bundle_path"])
        bundle.rename(bundle.with_name("missing"))
        code, report = self.run_cli("--resume")
        self.assertEqual(1, code)
        self.assertIn("catalog", report["next_step"])
        self.assertEqual(state, self.state())

    def test_lost_journal_and_restored_download_keep_withdrawal(self):
        self.set_window()
        self.run_cli()
        archive = refresh_export.offered(self.root)
        old = archive.read_bytes()
        key = self.rows[0]["id"]
        self.assertIn(key, self.downloaded())
        with patch.object(watchdog, "time", self.time):
            watchdog.run(self.cfg, watchdog.WITHDRAW, key)
        self.assertFalse(archive.exists())
        archive.write_bytes(old)
        (self.root / record.STATE).unlink()
        self.set_window(day=22)
        self.assertEqual(1, self.run_cli("--record-scheduled-result")[0])
        self.assertFalse(archive.exists())
        spec = self.standbys[record.name(self.routed)]["spec"]
        name = refresh_cluster.withdrawal_list(spec)
        data = self.cluster.get("configmap", name)["data"]
        mounted = self.root / eligibility.FILE_NAME
        mounted.write_text(data[eligibility.FILE_NAME])
        listed = eligibility.Reader(self.root).current()
        self.assertEqual("manual", listed.datasets[key]["evidence"])
        self.assertNotIn(key, self.bundle.by_id.keys() - listed.ids)

    def test_stale_record_cannot_approve_a_restoration(self):
        self.extent(EXTENT_A)
        self.run_window()
        record_path = self.root / record.STATE
        old = record_path.read_bytes()
        self.extent(EXTENT_B)
        self.run_window(day=16)
        self.assertEqual(0, self.run_cli("--use-previous")[0])
        record_path.write_bytes(old)
        self.cluster.deadline = self.tick + 60
        with (
            patch.object(watchdog, "time", self.time),
            self.assertRaisesRegex(record.RefreshStateError, "mismatch"),
        ):
            watchdog.run(self.cfg, watchdog.CHECK)

    def test_recovers_journal_with_incumbent_still_routed(self):
        # Simulate interruption after the pending write, before a forward
        # patch. Recovery must still update the selector to fence queued work.
        with (
            patch.object(
                refresh_candidate, "deploy", side_effect=TimeoutError
            ),
            patch.object(
                recovery, "retain_candidate", side_effect=InterruptedError
            ),
            self.assertRaises(InterruptedError),
        ):
            self.run_window()
        candidate = self.state()["pending"]
        self.assertEqual("seed", self.routed)
        self.assertEqual([], self.patches)
        with self.assertRaisesRegex(ValueError, "^k3s_refresh_slot_pending$"):
            self.run_window()
        self.assertEqual(
            {"status": "rolled_back"}, self.run_window(rollback=True)
        )
        self.assert_rolled_back()
        self.assertEqual(["seed"], self.patches)
        self.assertEqual(candidate, self.state()["previous"])
        self.assertNotIn(candidate["slot"], self.replicas)

    def test_recovers_journal_with_candidate_already_routed(self):
        # Simulate interruption after the forward patch, before completion
        # could be durably recorded.
        self.reject_routed = True
        with (
            patch.object(recovery, "recover", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.run_window()
        candidate = self.state()["pending"]
        self.assertEqual(candidate["slot"], self.routed)
        self.standbys[record.API]["spec"]["replicas"] = 0
        with self.no_api_start(), self.assertRaises(TimeoutError):
            self.run_window(rollback=True)
        self.assertEqual(1, self.replicas["seed"])
        self.assertEqual([candidate["slot"]], self.patches)

        self.set_window()
        self.assertEqual(
            (0, {"status": "rolled_back", "idle_api": "ok"}),
            self.run_cli("--rollback"),
        )
        self.assert_rolled_back()
        self.assertEqual([candidate["slot"], "seed"], self.patches)
        self.assertIn((SEED_POD_IP, "seed", "/readyz"), self.probes[-3:])
        # The answer can get lost, so somebody types the command again.
        journal, asked = self.state(), len(self.probes)
        code, report = self.run_cli("--rollback")
        self.assertEqual((0, "nothing_pending"), (code, report["status"]))
        self.assertEqual(journal, self.state())
        self.assertGreater(len(self.probes), asked)
        self.assertEqual(candidate, self.state()["previous"])
        self.assertEqual(0, self.replicas[candidate["slot"]])
