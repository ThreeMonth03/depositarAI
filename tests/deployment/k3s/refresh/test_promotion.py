"""Check the journal and route after a failed switch."""

import unittest
from unittest.mock import Mock, patch

from depositarai.operations import refresh_policy
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import promotion, recovery
from depositarai.operations.deployment.refresh import record as journal
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.refresh.timing import ROLLBACK_RESERVE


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
