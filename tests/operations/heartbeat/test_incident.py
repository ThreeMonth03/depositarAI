"""Incident state survives damaged files and interrupted delivery."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from search.operations.heartbeat import incident

pytestmark = pytest.mark.unit

FIRST, SECOND = "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"


class IncidentStateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.primary = self.root / "alert-state.json"
        self.backup = self.root / "alert-state-backup.json"
        self.fd = os.open(self.root, os.O_DIRECTORY)
        self.addCleanup(os.close, self.fd)

    def observe(self, healthy, now=FIRST):
        return incident.observe_live(
            self.fd, observed_at=now, healthy=healthy, frontend_checked=True
        )

    def state(self):
        return json.loads(self.primary.read_bytes())

    def test_repairs_empty_and_oversized_copies(self):
        self.observe(True)
        self.primary.write_bytes(b"")
        self.backup.write_bytes(b"x" * (incident.STATE_LIMIT + 1))
        self.observe(False, SECOND)
        self.assertEqual(self.primary.read_bytes(), self.backup.read_bytes())
        self.assertTrue(self.state()["incident_open"])
        self.assertEqual(
            {self.primary.name, self.backup.name}, set(os.listdir(self.root))
        )

    def test_intact_copy_replays_an_event_the_last_run_did_not_send(self):
        with (
            patch.object(
                incident,
                "_finish_pending",
                side_effect=[None, InterruptedError],
            ),
            self.assertRaises(InterruptedError),
        ):
            self.observe(False)
        state = self.state()
        event = dict(state["pending_event"])
        state["pending_event"]["frontend_revision"] = "fixture-secret"
        self.primary.write_text(json.dumps(state))
        with self.assertLogs(incident._LOG, "INFO") as logs:
            self.assertEqual(self.observe(False, SECOND), ["fault"])
        reset, sent = [record.getMessage() for record in logs.records]
        self.assertEqual(
            reset,
            "frontend_monitor_reset file=alert-state.json reason=invalid",
        )
        self.assertEqual(json.loads(sent), event)
        self.assertIsNone(self.state()["pending_event"])

    def test_older_observation_cannot_change_the_incident(self):
        self.observe(False, SECOND)
        state = self.state()
        with self.assertRaisesRegex(ValueError, "observation_out_of_order"):
            self.observe(True, FIRST)
        self.assertEqual(self.state(), state)


if __name__ == "__main__":
    unittest.main()
