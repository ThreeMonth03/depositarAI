"""The switch to a new catalog, its journal, and the way back."""

import json
import subprocess
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, call, patch

from depositarai import private_io
from depositarai.catalog.index_name import scoped_query_user
from depositarai.operations import refresh_policy
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import (
    promotion,
    reader,
    recovery,
)
from depositarai.operations.deployment.refresh import record as journal
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.refresh.timing import ROLLBACK_RESERVE
from depositarai.operations.deployment.release import preflight

from .stand_in_site import POD_IP, SERVICE_IP, RefreshFixture


class PromotionTests(unittest.TestCase):
    def setUp(self):
        self.cluster = Mock()
        self.cluster.service.return_value = {
            "spec": {"selector": {journal.SLOT: "old"}}
        }
        self.active = {"slot": "old", "bundle_id": "a" * 64}
        self.pending = {"slot": "new", "bundle_id": "b" * 64}
        self.state = {
            "active": self.active,
            "pending": self.pending,
            "service_uid": "one",
        }
        self.cfg = {"seed": self.active}
        self.progress = refresh_status.Progress()
        self.save = Mock()

    def test_retry_only_the_final_write(self):
        self.cluster.switch.return_value = "switch-id"
        self.state["rejected"] = "c" * 64
        self.state["restored_slot"] = "old"
        self.save.side_effect = [OSError, None]
        promotion.promote(
            self.cluster,
            self.cfg,
            self.state,
            self.save,
            self.cluster.service.return_value,
            100,
            self.progress,
        )
        self.assertEqual(2, self.save.call_count)
        self.cluster.switch.assert_called_once()
        self.assertEqual(self.pending, self.state["active"])
        self.assertEqual(self.active, self.state["previous"])
        self.assertEqual(
            {"slot": "new", "id": "switch-id"}, self.state["catalog_switch"]
        )
        self.assertNotIn("restored_slot", self.state)
        self.assertNotIn("rejected", self.state)
        self.assertTrue(journal.rejected(self.state, "c" * 64))
        self.assertEqual(100 - ROLLBACK_RESERVE, self.cluster.deadline)

    def test_a_rollback_with_nothing_pending_still_checks_the_route(self):
        self.state.pop("pending")
        args = (self.cluster, self.cfg, self.state, self.save, self.progress)
        result = refresh._manual(*args, rollback=True, restore=False)
        self.assertEqual({"status": "nothing_pending"}, result)
        self.cluster.verify_route.assert_called_once_with(self.active, "one")
        self.cluster.switch.assert_not_called()
        self.save.assert_not_called()

    def test_return_rejects_the_catalog_that_was_left(self):
        self.state["returning"] = 1
        promotion.promote(
            self.cluster,
            self.cfg,
            self.state,
            self.save,
            self.cluster.service.return_value,
            100,
            self.progress,
        )
        self.assertEqual("new", self.state["restored_slot"])
        self.assertEqual(self.active["bundle_id"], self.state["rejected"])
        self.assertIsNone(journal.rollback_catalog(self.state))

    def test_failed_return_preserves_rejections_and_restores_the_route(self):
        self.state.update(
            returning=1, rejected="c" * 64, rejected_catalogs=["d" * 64]
        )
        self.save.side_effect = [OSError, OSError, None]
        with self.assertRaises(OSError):
            promotion.promote(
                self.cluster,
                self.cfg,
                self.state,
                self.save,
                self.cluster.service.return_value,
                100,
                self.progress,
            )
        self.assertEqual(self.active, self.state["active"])
        self.assertEqual(["d" * 64], self.state["rejected_catalogs"])
        self.assertEqual("c" * 64, self.state["rejected"])
        self.assertEqual(100, self.cluster.deadline)
        self.assertEqual("commit", self.progress.stage)
        self.assertNotIn("pending", self.state)

    def test_journal_must_belong_to_this_service_and_switch(self):
        service = {
            "metadata": {"uid": "one", "annotations": {journal.SWITCH: "2"}},
            "spec": {"selector": {journal.SLOT: "old"}},
        }
        self.state["catalog_switch"] = {"slot": "old", "id": "2"}
        journal.require_current(self.state, service)
        for changed in (
            {"service_uid": "another"},
            {"catalog_switch": {"slot": "old", "id": "1"}},
        ):
            with self.assertRaises(journal.RefreshStateError):
                journal.require_current(self.state | changed, service)

    def test_a_second_switch_keeps_a_rejected_catalog_unavailable(self):
        self.state["rejected"] = self.active["bundle_id"]
        self.state["rejected_catalogs"] = [self.active["bundle_id"]]
        journal.resume(self.state)
        self.assertEqual(
            [self.active["bundle_id"]], self.state["rejected_catalogs"]
        )

    def test_a_failed_commit_keeps_the_verified_route(self):
        self.save.side_effect = OSError
        with self.assertRaises(OSError):
            promotion.promote(
                self.cluster,
                self.cfg,
                self.state,
                self.save,
                self.cluster.service.return_value,
                100,
                self.progress,
            )
        self.assertEqual("commit", self.progress.stage)
        self.assertEqual(2, self.save.call_count)
        failure = refresh._failed(OSError("private"), self.progress.stage)
        self.assertNotIn("private", str(failure))
        step = refresh_policy.next_step(failure)
        self.assertIn("finish-an-interrupted-refresh", step["next_step"])
        self.assertEqual(
            [("old", "new")],
            [item.args[1:] for item in self.cluster.switch.call_args_list],
        )
        self.cluster.verify_route.assert_called_once_with(self.pending, "one")

    def test_recovery_must_fence_a_queued_switch_even_on_the_old_slot(self):
        self.cluster.switch.side_effect = [OSError, OSError, OSError]
        with self.assertRaises(OSError):
            recovery.recover(
                self.cluster,
                self.state,
                self.save,
                refresh_preflight.catalog_index_name(self.active),
                self.progress,
            )
        self.assertEqual(3, self.cluster.switch.call_count)
        self.assertIn("pending", self.state)
        self.save.assert_not_called()

    def test_a_stopped_api_gets_its_whole_start_before_the_route_returns(self):
        self.cluster.deadline = 100
        self.cluster.get.return_value = {"spec": {"replicas": 0}}
        self.cluster.target.return_value = ("pod", "address")
        with patch.object(recovery, "set_api_replicas"):
            recovery.warm_rollback_target(self.cluster, self.state)
        wait = self.cluster.call.call_args.kwargs["timeout"]
        self.assertEqual(recovery.API_ROLLOUT_SECONDS, wait)
        self.assertEqual(100 + wait, self.cluster.deadline)

    def test_the_live_slot_cannot_be_scaled_down(self):
        self.assertFalse(
            recovery.idle_api(self.cluster, self.state, "old", self.progress)
        )
        self.cluster.call.assert_not_called()
        self.state["previous"] = self.active
        self.assertIsNone(recovery.retired_slot(self.cfg, self.state))

    def test_the_first_catalog_index_is_never_retired(self):
        self.state["previous"] = {**self.active, "slot": "other"}
        self.assertIsNone(recovery.retired_slot(self.cfg, self.state))


class NightlyPromotionTests(RefreshFixture):
    def test_routed_incumbent_manifest_refuses_promotion(self):
        self.wrong_manifest = True
        with self.assertRaises(TimeoutError):
            self.run_window()
        candidate_slot, _ = self.patches
        self.assertIn((SERVICE_IP, candidate_slot, "/v1/version"), self.probes)
        self.assert_rolled_back()

    def test_missed_promotion_window_keeps_incumbent(self):
        self.time.sleep.side_effect = lambda seconds: self.advance(
            seconds + 180
        )
        report = self.run_window()
        self.assertEqual("deferred", report["status"])
        self.assertEqual("promotion_window_missed", report["reason"])
        self.candidate_status.assert_called_once_with(30)
        self.assertEqual([], self.patches)
        self.assert_rolled_back()

    def test_reverification_fails_before_the_first_route_patch(self):
        self.candidate_status.side_effect = [200, 503]
        with self.assertRaisesRegex(
            refresh_cluster.APIStatusError, "^k3s_refresh_api_status$"
        ):
            self.run_window()
        self.assertEqual(
            [call(30), call(30)], self.candidate_status.call_args_list
        )
        self.assertEqual([], self.patches)
        self.assert_rolled_back()

    def test_a_different_withdrawal_list_during_wait_blocks_the_switch(self):
        def change_list(seconds):
            self.advance(seconds)
            self.withdrawn[self.rows[0]["id"]] = {
                "evidence": "manual",
                "observed_at": "2026-12-15T18:05:00Z",
            }
            slot = self.state()["pending"]["slot"]
            spec = self.standbys[journal.name(slot)]["spec"]
            for volume in spec["template"]["spec"]["volumes"]:
                if volume["name"] == "eligibility":
                    volume["configMap"]["name"] = "old-list"

        self.time.sleep.side_effect = change_list
        self.set_window()
        code, result = self.run_cli()
        self.assertEqual((1, "failed"), (code, result["status"]))
        self.assertFalse(self.patches)
        self.assert_rolled_back()

    def test_ready_route_confirms_candidate_and_query_only_access(self):
        self.use_patch(reader.Reader, "_scale", side_effect=AssertionError)

        def wait_with_lock(seconds):
            self.assertEqual([], self.patches)
            self.assertEqual("seed", self.routed)
            self.assertEqual(
                (POD_IP, self.state()["pending"]["slot"], "/readyz"),
                self.probes[-1],
            )
            with (
                self.assertRaises(BlockingIOError),
                private_io.locked_directory(self.root),
            ):
                self.fail("refresh lock released before promotion")
            self.advance(seconds)

        self.time.sleep.side_effect = wait_with_lock
        report = self.run_window()
        self.assertEqual("refreshed", report["status"])
        state = self.state()
        self.assertNotIn("pending", state)
        self.assertEqual("seed", state["previous"]["slot"])
        active = state["active"]
        self.assertEqual(self.routed, active["slot"])
        self.assertEqual(active["bundle_id"], report["bundle_id"])
        deployment = journal.name(self.routed)
        pod = self.standbys[deployment]["spec"]["template"]["spec"]
        volumes = {item["name"]: item for item in pod["volumes"]}
        self.assertEqual(
            deployment, volumes["query-credentials"]["secret"]["secretName"]
        )
        self.assertEqual(
            deployment, volumes["query-binding"]["configMap"]["name"]
        )
        self.assertEqual(
            [
                (POD_IP, self.routed, "/v1/version"),
                (POD_IP, self.routed, "/readyz"),
                (SERVICE_IP, self.routed, "/v1/version"),
                (SERVICE_IP, self.routed, "/readyz"),
            ],
            self.probes[-4:],
        )
        active_index = self.indexes[
            refresh_preflight.catalog_index_name(active)
        ]
        self.assertEqual(
            "true",
            active_index.definition["settings"]["index"]["blocks.write"],
        )
        self.assertIn(scoped_query_user(active_index.index), self.users)

    def test_release_preflight_consumes_the_refresh_journal(self):
        def active_slot():
            output = StringIO()
            with redirect_stdout(output):
                status = preflight.main(
                    ["--active-refresh-slot", str(self.root)]
                )
            return status, json.loads(output.getvalue())

        def hold_candidate(seconds):
            self.assertEqual(
                (
                    1,
                    {
                        "status": "blocked",
                        "code": preflight.REFRESH_SLOT_REFUSAL,
                    },
                ),
                active_slot(),
            )
            self.advance(seconds)

        self.time.sleep.side_effect = hold_candidate
        self.assertEqual("refreshed", self.run_window()["status"])
        self.time.sleep.assert_called_once()
        self.assertNotEqual("seed", self.routed)
        self.assertEqual(
            (0, {"status": "ready", "code": "ok", "slot": self.routed}),
            active_slot(),
        )

    def test_rollback_rereads_after_timed_out_forward_commits(self):
        self.race = True
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_window()
        self.assertEqual([self.delayed, "seed"], self.patches)
        self.assert_rolled_back()

    def test_routed_readiness_failure_rolls_back(self):
        self.use_candidate_rollout(ready_after=0)
        self.reject_routed = True
        with self.assertRaises(TimeoutError):
            self.run_window()
        candidate, _ = self.patches
        self.assertIn((POD_IP, candidate, "/readyz"), self.probes)
        self.assertIn((SERVICE_IP, candidate, "/readyz"), self.probes)
        self.assert_rolled_back()
        standby = self.standbys[journal.name(candidate)]
        self.assertEqual(0, standby["spec"]["replicas"])
