"""The return to the catalog before the last refresh."""

import json
import subprocess
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from depositarai import private_io
from depositarai.catalog import embedding
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import (
    record,
    recovery,
)
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.release import preflight
from depositarai.serialization import canonical_json

from .stand_in_site import (
    EXTENT_A,
    SEED_POD_IP,
    SERVICE_IP,
    RefreshFixture,
)


class PreviousCatalogTests(RefreshFixture):
    def setUp(self):
        super().setUp()
        self.set_window()
        self.assertEqual(0, self.run_cli()[0])
        self.before = self.state()
        self.current = self.routed
        self.patches.clear()

    def leave(self):
        return self.run_cli("--use-previous")

    def assert_unchanged(self):
        self.assertEqual(self.current, self.routed)
        expected = {
            **self.before,
            "catalog_switch": {
                "slot": self.current,
                "id": self.annotations[record.SWITCH],
                "day": self.before["day"],
                "pending": False,
            },
        }
        self.assertEqual(expected, self.state())

    def test_restored_catalog_survives_retry_and_next_night(self):
        code, report = self.leave()
        self.assertEqual(0, code)
        self.assertEqual("restored", report["status"])
        self.assertEqual("seed", self.routed)
        restored = self.state()
        self.assertEqual(self.before["previous"], restored["active"])
        self.assertEqual(self.before["active"], restored["previous"])
        self.assertNotIn("pending", restored)
        self.assertTrue(
            (self.root / "cache/download/made-from")
            .read_text()
            .startswith(self.cfg["seed"]["bundle_id"])
        )
        self.assertEqual(0, self.leave()[0])
        self.assertEqual(["seed"], self.patches)
        self.set_window(day=16)
        code, report = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "paused"), (code, report["status"]))
        self.assertIn("next_step", report)
        self.assertEqual(restored, self.state())
        self.assertEqual(["seed"], self.patches)
        self.assertEqual("refresh_failed", self.refresh_alarm())

    def refresh_alarm(self):
        with (
            patch.object(
                refresh_status,
                "STATUS_FILE",
                self.root / "last-run.json",
            ),
        ):
            return refresh_status.check()

    def test_manual_refresh_after_correction_releases_the_hold(self):
        self.assertEqual(0, self.leave()[0])
        self.set_window(day=16)
        self.extent(EXTENT_A)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.set_window(day=17)
        self.assertEqual(
            "unchanged", self.run_cli("--record-scheduled-result")[1]["status"]
        )
        self.assertEqual("seed", self.routed)

    def test_return_after_correction_cannot_restore_rejected(self):
        self.assertEqual(0, self.leave()[0])
        self.set_window(day=16)
        self.extent(EXTENT_A)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.assertEqual("no_previous_catalog", self.leave()[1].get("reason"))
        self.assertEqual("seed", self.routed)

    def test_resume_by_day_keeps_the_rejection(self):
        self.assertEqual(0, self.leave()[0])
        self.set_window(day=16, minute=60)
        for _ in range(2):
            self.assertEqual(0, self.run_cli("--resume")[0])
        self.set_window(day=17)
        self.assertEqual(
            "catalog_rejected",
            self.run_cli("--record-scheduled-result")[1]["reason"],
        )
        self.assertEqual("seed", self.routed)

    def test_a_hold_for_another_slot_does_not_stop_refresh(self):
        self.assertEqual(0, self.leave()[0])
        state = self.state()
        state["active"]["slot"] = "a" * 16
        self.routed = state["active"]["slot"]
        (self.root / record.STATE).write_text(json.dumps(state))
        self.set_window(day=16)
        with (
            patch.object(
                refresh, "refresh_once", return_value={"status": "unchanged"}
            ),
            patch.object(refresh_export, "write"),
            patch.object(self.cluster, "verify_route"),
        ):
            self.assertEqual(
                "unchanged",
                self.run_cli("--record-scheduled-result")[1]["status"],
            )
            self.assertEqual("no_previous_catalog", self.leave()[1]["reason"])

    def test_resume_interrupted_after_the_write(self):
        self.assertEqual(0, self.leave()[0])
        save = private_io.write_json

        def interrupted(*args, **kwargs):
            save(*args, **kwargs)
            raise KeyboardInterrupt

        with patch.object(private_io, "write_json", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.run_cli("--resume")
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])
        self.assertEqual("no_previous_catalog", self.leave()[1]["reason"])

    def test_return_repairs_a_journal_with_reversed_slots(self):
        self.assertEqual(0, self.leave()[0])
        state = self.state()
        state.update(active=state["previous"], previous=state["active"])
        self.routed = self.current
        (self.root / record.STATE).write_text(json.dumps(state))
        self.assertEqual("restored", self.leave()[1]["status"])
        self.assertEqual("seed", self.routed)

    def test_return_without_a_journal(self):
        (self.root / record.STATE).unlink()
        code, result = self.leave()
        self.assertEqual(1, code)
        self.assertEqual("k3s_refresh_journal_missing", result["error_code"])
        self.assertIn("refresh.json", result["next_step"])
        self.cfg.pop("embedding")
        self.assertEqual("refresh_disabled", self.leave()[1]["reason"])

    def test_manual_retry_cannot_republish_the_rejected_bundle(self):
        self.assertEqual(0, self.leave()[0])
        self.set_window(day=16)
        code, result = self.run_cli()
        self.assertEqual((1, "paused"), (code, result["status"]))
        self.assertEqual("seed", self.routed)
        self.assertEqual(["seed"], self.patches)
        self.assertEqual(0, self.leave()[0])
        self.assertEqual("seed", self.routed)

    def test_failed_candidate_is_not_a_previous_catalog(self):
        self.candidate_status.side_effect = [200, 503]
        self.extent(EXTENT_A)
        self.set_window(day=16)
        self.assertEqual(1, self.run_cli()[0])
        self.before = self.state()
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_missing_bundle_or_changed_service_refuses_the_switch(self):
        with patch.object(self.cluster, "service", side_effect=ValueError):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        bundle = Path(self.before["previous"]["bundle_path"])
        bundle.rename(bundle.with_name("missing"))
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_delayed_switch_between_pending_and_committed_journals(self):
        # Lose the reply and stop before the usual cleanup can run.
        self.race = True
        with (
            patch.object(recovery, "recover", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.leave()
        pending = self.state()
        previous = pending["pending"]
        self.assertEqual(self.before["previous"], previous)
        self.assertEqual(self.current, self.routed)
        self.assertEqual(previous["slot"], self.delayed)

        # The queued patch lands between recovery's read and its first patch.
        self.assertEqual(0, self.run_cli("--rollback")[0])
        self.assertEqual([previous["slot"], self.current], self.patches)
        self.assert_unchanged()
        self.cluster.verify_route(
            self.before["active"], pending["service_uid"]
        )
        eligible = record.rollback_catalog(self.state())
        self.assertEqual(
            self.seed.index, refresh_preflight.catalog_index_name(eligible)
        )

        self.race = False
        self.assertEqual("restored", self.leave()[1]["status"])
        committed = self.state()
        self.assertEqual(previous, committed["active"])
        self.cluster.verify_route(previous, pending["service_uid"])
        self.assertEqual(self.before["active"], committed["previous"])
        rejected = committed["previous"]["bundle_id"]
        self.assertTrue(record.rejected(committed, rejected))
        self.assertIsNone(record.rollback_catalog(committed))
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])
        self.assertTrue(record.rejected(self.state(), rejected))
        self.assertEqual("no_previous_catalog", self.leave()[1]["reason"])
        self.assertEqual(previous["slot"], self.routed)

    def test_interrupted_return_is_recoverable_with_rollback(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        with (
            patch.object(recovery, "recover", side_effect=InterruptedError),
            patch.object(
                self.cluster, "switch", side_effect=self.switch_then_lose_reply
            ),
        ):
            self.assertEqual(1, self.leave()[0])
        self.assertEqual("seed", self.routed)
        self.assertIn("pending", self.state())
        self.assertEqual(1, self.leave()[0])
        self.assertEqual(0, self.run_cli("--rollback")[0])
        self.assert_unchanged()
        self.assertEqual(0, self.replicas["seed"])
        self.assertEqual(0, self.leave()[0])

    def switch_then_lose_reply(self, *args, **kwargs):
        type(self.cluster).switch(self.cluster, *args, **kwargs)
        raise TimeoutError

    def test_cold_start_failure_returns_the_standby_to_zero(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        with self.no_api_start():
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(0, self.replicas["seed"])
        self.assertEqual([], self.patches)

    def test_late_start_cannot_wake_the_standby_after_a_timeout(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        delayed = []

        def lose_start(verb, kind, *args, **options):
            if verb == "patch" and kind == "deployment" and not delayed:
                delayed.append((verb, kind, *args))
                raise subprocess.TimeoutExpired("start", 5)
            return self.kube_call(verb, kind, *args, **options)

        with patch.object(self.cluster, "call", lose_start):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        with self.assertRaises(subprocess.CalledProcessError):
            self.kube_call(*delayed[0])
        self.assertEqual(0, self.replicas["seed"])

    def test_failure_after_pending_replace_leaves_the_original_record(self):
        original = private_io.write_json

        def lose_reply(fd, name, value, **options):
            original(fd, name, value, **options)
            if name == record.STATE and "pending" in value:
                raise OSError

        with patch.object(private_io, "write_json", lose_reply):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_busy_lock_does_not_start_a_return(self):
        with private_io.locked_directory(self.root):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_return_to_a_generation_survives_release_preflight(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        old = self.standbys[record.api_name(self.current)]
        old["spec"]["replicas"] = 0
        self.manifests.pop(self.current)
        self.manifests[self.current] = self.before["active"]["manifest"]
        self.assertEqual(0, self.leave()[0])
        self.assertEqual(self.current, self.routed)
        self.assertEqual(self.before["active"], self.state()["active"])
        self.assertEqual(
            self.current, preflight._active_refresh_slot(self.root)
        )

    def test_mismatched_standby_revision_refuses_before_startup(self):
        self.before["previous"]["revision"] = "2" * 40
        (self.root / record.STATE).write_bytes(canonical_json(self.before))
        self.standbys[record.API]["spec"]["replicas"] = 0
        with redirect_stderr(StringIO()) as err:
            code, result = self.leave()
        self.assertEqual(1, code)
        self.assertEqual("failed", result["status"])
        self.assertEqual("previous_release", result["reason"])
        self.assertNotIn("stage", result)
        self.assertIn("previous release", err.getvalue())
        self.assertNotIn("pending", err.getvalue())
        self.assert_unchanged()
        self.assertEqual(0, self.replicas["seed"])
        self.assertEqual([], self.patches)

    def test_stale_withdrawal_list_cannot_reintroduce_a_dataset(self):
        pod = self.standbys[record.API]["spec"]["template"]["spec"]
        [volume] = [
            item for item in pod["volumes"] if item["name"] == "eligibility"
        ]
        volume["configMap"]["name"] = "old-list"
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_failed_save_after_replace_restores_the_previous_record(self):
        original = private_io.write_json

        def lose_reply(fd, name, value, **options):
            original(fd, name, value, **options)
            if name == record.STATE and value["active"]["slot"] == "seed":
                raise OSError

        with patch.object(private_io, "write_json", lose_reply):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(["seed", self.current], self.patches)

    def test_cold_standby_is_ready_before_the_switch(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.probes.clear()
        self.assertEqual(0, self.leave()[0])
        self.assertEqual(1, self.replicas["seed"])
        self.assertEqual("seed", self.routed)
        self.assertIn((SEED_POD_IP, "seed", "/readyz"), self.probes)
        self.assertIn((SERVICE_IP, "seed", "/readyz"), self.probes)

    def test_previous_catalog_must_match_the_shared_encoder(self):
        self.cfg["embedding"][embedding.CATALOG_MANIFEST] = (
            embedding.R07_MODEL_DIGEST
        )
        code, _ = self.leave()
        self.assertEqual(1, code)
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_a_hole_in_the_previous_index_prevents_return(self):
        self.seed.documents.pop(self.rows[-1]["id"])
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_missing_index_or_deployment_refuses_before_switching(self):
        self.preflight_client.request.side_effect = None
        self.preflight_client.request.return_value = (404, {})
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.preflight_client.request.return_value = (200, {})
        del self.standbys[record.API]
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_bad_standby_restores_the_original_replica_count(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.manifests["seed"] = "0" * 64
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(0, self.replicas["seed"])
        self.assertEqual([], self.patches)

    def test_timed_out_patch_is_fenced_even_when_it_lands_late(self):
        self.race = True
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(["seed", self.current], self.patches)
        self.assertEqual(1, self.replicas["seed"])

    def test_failed_route_check_restores_the_cold_standby(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        original = self.cluster.probe_routed

        def reject_seed(peer, release):
            if self.routed == "seed":
                raise ValueError
            original(peer, release)

        with patch.object(self.cluster, "probe_routed", reject_seed):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(["seed", self.current], self.patches)
        self.assertEqual(0, self.replicas["seed"])

    def test_record_failure_after_switch_restores_the_site(self):
        original = private_io.write_json

        def fail_commit(fd, name, value, **options):
            if name == record.STATE and value["active"]["slot"] == "seed":
                raise OSError
            original(fd, name, value, **options)

        with patch.object(private_io, "write_json", fail_commit):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(["seed", self.current], self.patches)
        self.assertEqual(1, self.replicas["seed"])
