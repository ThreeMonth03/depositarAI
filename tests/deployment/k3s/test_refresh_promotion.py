"""Check the journal and route after a failed switch."""

import unittest
from unittest.mock import Mock

from depositarai.operations import refresh_policy
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import promotion, recovery
from depositarai.operations.deployment.refresh import record as journal
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.deployment.refresh import status as refresh_status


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
        failure = refresh._failed(OSError(), self.progress.stage)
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

    def test_the_live_slot_cannot_be_scaled_down(self):
        self.assertFalse(
            recovery.idle_api(self.cluster, self.state, "old", self.progress)
        )
        self.cluster.call.assert_not_called()
        self.state["previous"] = self.active
        self.assertIsNone(recovery.retired_slot(self.cfg, self.state))

    def test_the_seed_index_is_never_retired(self):
        self.state["previous"] = {**self.active, "slot": "other"}
        self.assertIsNone(recovery.retired_slot(self.cfg, self.state))
