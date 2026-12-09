"""Exercise real state IO and a mock sink with synthetic cron snapshots."""

from datetime import datetime
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
from stat import S_IMODE
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from search.operations.deployment.frontend.alert import (
    AlertMonitorError,
    MockSink,
    replay_cron_receipt,
)


TTL = 900
FIRST = "2026-01-01T00:00:00Z"
OK = {
    "schema_version": 3,
    "deployment_mode": "private",
    "project": "fixture-frontend",
    "origin": "https://frontend.example.test",
    "conversation_contract_version": 12,
    "status": "frontend_checked",
    "frontend_revision": "a" * 40,
    "api_revision": "b" * 40,
    "catalog_manifest_sha256": "c" * 64,
    "runtime": {},
    "homepage_verified": True,
    "assets_verified": 1,
    "authenticated_version_status": 200,
    "backend_identity_verified": True,
    "unauthenticated_version_status": 401,
    "upstream_tls_verified": True,
    "deployment_performed": False,
    "public_readiness_verified": False,
    "model_inference_verified": False,
}
OK_BYTES = json.dumps(OK).encode()
FAILURE = b'{"error":"frontend_check_failed"}\n'
LOGGER = "search.operations.deployment.frontend.alert"
SUBPROCESS = """
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from search.operations.deployment.frontend.alert import (
    AlertMonitorError, MockSink, replay_cron_receipt,
)

receipt, output, now, ttl = json.load(sys.stdin)
sink = MockSink()

def send(event):
    sink(event)
    if sys.argv[2] == "interrupt":
        print(json.dumps(event), flush=True)
        os._exit(71)

try:
    status = replay_cron_receipt(
        Path(sys.argv[1]),
        receipt.encode(),
        output.encode(),
        now=datetime.fromisoformat(now),
        ttl_seconds=ttl,
        sink=send,
    ).status
except AlertMonitorError as error:
    status = str(error)
print(json.dumps([status, list(sink.events.values())]))
"""


def receipt_for(
    output, *, checked_at=FIRST, exit_code=0, run_sequence=None, **ordering
):
    sequence = {} if run_sequence is None else {"run_sequence": run_sequence}
    return json.dumps(
        {
            "checked_at": checked_at,
            "exit_code": exit_code,
            "output_sha256": sha256(output).hexdigest(),
            **sequence,
            **ordering,
        }
    ).encode()


class AlertTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="frontend-alert-")
        self.addCleanup(temporary.cleanup)
        self.state_root = Path(temporary.name).resolve()
        self.state_path = self.state_root / "alert-state.json"
        self.backup_path = self.state_root / "alert-state-backup.json"
        self.sink = MockSink()

    def observe(self, receipt, output, now=FIRST, **options):
        return replay_cron_receipt(
            self.state_root,
            receipt,
            output,
            now=datetime.fromisoformat(now),
            ttl_seconds=options.pop("ttl_seconds", TTL),
            sink=options.pop("sink", self.sink),
            **options,
        )

    def state(self):
        return json.loads(self.state_path.read_bytes())

    def test_receipt_classification(self):
        receipt = receipt_for(OK_BYTES)
        now = "2026-01-01T00:14:59Z"
        cases = (
            (None, OK_BYTES, "heartbeat_missing"),
            (receipt, None, "heartbeat_missing"),
            (b'{"exit_code":0}', OK_BYTES, "heartbeat_invalid"),
            (receipt, FAILURE, "digest_mismatch"),
            (receipt_for(b"", exit_code=124), b"", "checker_failed"),
            (
                receipt_for(FAILURE, exit_code=0),
                FAILURE,
                "checker_output_invalid",
            ),
            (receipt, OK_BYTES, "ok"),
        )
        for run, output, status in cases:
            with self.subTest(status=status):
                self.state_path.unlink(missing_ok=True)
                self.backup_path.unlink(missing_ok=True)
                self.assertEqual(self.observe(run, output, now).status, status)
                if status == "ok":
                    self.assertEqual(
                        self.observe(run, output, now).status,
                        "awaiting_update",
                    )

    def test_rejects_invalid_and_future_run_fields(self):
        malformed = (
            {"checked_at": "2026-02-31T00:00:00Z"},
            {"checked_at": "2026-01-01T00:00:01Z"},
            {"checked_at": "2026-01-01T00:00:00+00:00"},
            {"exit_code": True},
            {"exit_code": 256},
            {"output_sha256": "x" * 64},
            {"run_id": None},
            {"run_id": "incorrect-id"},
            {"run_sequence": None},
            {"run_sequence": True},
            {"run_sequence": 0},
            {"run_sequence": "1"},
            {"run_sequence": 2**63},
        )
        for patch in malformed:
            with self.subTest(patch=patch):
                fields = json.loads(receipt_for(OK_BYTES))
                fields.update(patch)
                result = self.observe(json.dumps(fields).encode(), OK_BYTES)
                self.assertEqual(result.status, "heartbeat_invalid")
                self.assertIsNone(result.exit_code)
                self.assertIsNone(result.checked_at)

    def test_recovery_requires_current_checker_proof(self):
        cases = (
            ("schema_version", 999),
            ("schema_version", 3.0),
            ("conversation_contract_version", 999),
            ("conversation_contract_version", None),
            ("homepage_verified", False),
            ("assets_verified", 0),
            ("backend_identity_verified", None),
            ("authenticated_version_status", 401),
            ("unauthenticated_version_status", 200),
            ("upstream_tls_verified", False),
            ("upstream_tls_verified", 1),
        )
        tick = "2026-01-01T00:01:00Z"
        for field, value in cases:
            with self.subTest(field=field, value=value):
                self.state_path.unlink(missing_ok=True)
                self.backup_path.unlink(missing_ok=True)
                sink = MockSink()
                self.observe(None, None, sink=sink)
                checker = {**OK, field: value}
                if value is None:
                    del checker[field]
                output = json.dumps(checker).encode()
                result = self.observe(
                    receipt_for(output, checked_at=tick),
                    output,
                    tick,
                    sink=sink,
                )
                self.assertEqual(result.status, "checker_output_invalid")
                self.assertTrue(self.state()["incident_open"])
                self.assertEqual(
                    [event["kind"] for event in sink.events.values()],
                    ["fault"],
                )

    def test_failure_first_seen_during_lock_skip_is_judged_on_normal_read(
        self,
    ):
        failure = receipt_for(FAILURE, exit_code=1, run_sequence=1)
        result = self.observe(failure, FAILURE, lock_skipped=True)
        self.assertEqual(result.status, "lock_skipped")
        self.assertFalse(self.sink.events)
        self.assertEqual(
            self.observe(failure, FAILURE).status, "checker_failed"
        )
        self.assertEqual(
            self.observe(failure, FAILURE).status, "awaiting_update"
        )
        self.assertEqual(
            [event["status"] for event in self.sink.events.values()],
            ["checker_failed"],
        )

    def test_versioned_receipts_order_distinct_completions_in_one_second(self):
        order = {
            "schema_version": 1,
            "run_epoch": "b2f54491-cba0-4919-9aad-8ab51156c39f",
        }
        failure = receipt_for(FAILURE, exit_code=1, run_sequence=1, **order)
        success = receipt_for(OK_BYTES, run_sequence=2, **order)
        self.assertEqual(
            self.observe(failure, FAILURE).status, "checker_failed"
        )
        self.assertEqual(self.observe(success, OK_BYTES).status, "ok")
        self.assertEqual(
            self.observe(failure, FAILURE).status, "awaiting_update"
        )
        self.assertEqual(
            [event["kind"] for event in self.sink.events.values()],
            ["fault", "recovered"],
        )

    def test_lock_skip_and_replayed_success_cannot_recover(self):
        self.observe(None, None)
        checked_at = "2026-01-01T00:01:00Z"
        receipt = receipt_for(OK_BYTES, checked_at=checked_at)
        next_tick = "2026-01-01T00:02:00Z"
        for now, skip, status in (
            (checked_at, True, "lock_skipped"),
            (next_tick, False, "awaiting_update"),
            ("2026-01-01T00:16:00Z", True, "stale"),
        ):
            with self.subTest(status=status):
                result = self.observe(
                    receipt, OK_BYTES, now, lock_skipped=skip
                )
                self.assertEqual(result.status, status)
                self.assertTrue(self.state()["incident_open"])
        self.assertEqual(len(self.sink.events), 1)

    def test_changed_fault_symptoms_stay_in_one_incident(self):
        self.observe(None, None)
        self.observe(receipt_for(OK_BYTES), FAILURE)
        failure = receipt_for(FAILURE, checked_at=FIRST, exit_code=1)
        self.observe(failure, FAILURE)
        result = self.observe(failure, FAILURE, "2026-01-01T00:15:00Z")
        self.assertEqual(result.status, "stale")
        self.assertEqual(len(self.sink.events), 1)

    def test_last_success_cannot_clear_a_new_incident(self):
        receipt = receipt_for(OK_BYTES)
        self.observe(receipt, OK_BYTES)
        now = "2026-01-01T00:01:00Z"
        self.observe(receipt, FAILURE, now)
        self.assertEqual(
            self.observe(receipt, OK_BYTES, now).status, "awaiting_update"
        )
        self.assertTrue(self.state()["incident_open"])
        self.assertEqual(len(self.sink.events), 1)

    def test_legacy_state_keeps_success_at_the_watermark_from_recovering(self):
        receipt = receipt_for(OK_BYTES)
        self.observe(receipt, OK_BYTES)
        tick = "2026-01-01T00:01:00Z"
        self.observe(None, None, tick)
        legacy = self.state()
        del legacy["last_run_sequence"]
        del legacy["runs"]
        self.state_path.write_text(json.dumps(legacy))

        self.assertEqual(
            self.observe(receipt, OK_BYTES, tick).status, "awaiting_update"
        )
        self.assertTrue(self.state()["incident_open"])
        self.assertEqual(
            self.observe(
                receipt_for(OK_BYTES, checked_at=tick), OK_BYTES, tick
            ).status,
            "ok",
        )
        self.assertEqual(
            [event["kind"] for event in self.sink.events.values()],
            ["fault", "recovered"],
        )

    def test_same_second_legacy_success_cannot_prove_recovery(self):
        self.observe(receipt_for(FAILURE, exit_code=1), FAILURE)
        self.assertEqual(
            self.observe(receipt_for(OK_BYTES), OK_BYTES).status,
            "awaiting_update",
        )
        self.assertTrue(self.state()["incident_open"])
        newer = "2026-01-01T00:01:00Z"
        self.assertEqual(
            self.observe(
                receipt_for(OK_BYTES, checked_at=newer), OK_BYTES, newer
            ).status,
            "ok",
        )

    def run_observation(
        self, now, checked_at, output, exit_code, mode="run", run_sequence=None
    ):
        receipt = receipt_for(
            output,
            checked_at=checked_at,
            exit_code=exit_code,
            run_sequence=run_sequence,
        )
        return subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                SUBPROCESS,
                str(self.state_root),
                mode,
            ],
            input=json.dumps([receipt.decode(), output.decode(), now, TTL]),
            text=True,
            capture_output=True,
            timeout=20,
        )

    def assert_process_observation(
        self, minute, checked_at, output, exit_code, status, kinds
    ):
        now = f"2026-01-01T00:{minute:02d}:00Z"
        completed = self.run_observation(now, checked_at, output, exit_code)
        completed.check_returncode()
        actual_status, events = json.loads(completed.stdout)
        self.assertEqual(actual_status, status)
        self.assertEqual([event["kind"] for event in events], kinds)
        expected_diagnostics = (
            "frontend_monitor_reset file=alert-state.json reason=missing\n"
            "frontend_monitor_reset file=alert-state-backup.json "
            "reason=missing\n"
            if minute == 0
            else ""
        )
        self.assertEqual(completed.stderr, expected_diagnostics)
        for event in events:
            self.assertEqual(event["observed_at"], now)
            self.assertEqual(event["checked_at"], checked_at)
            self.assertEqual(event["status"], status)
            self.assertEqual(event["exit_code"], exit_code)
        self.assertEqual(self.state()["last_observed_at"], now)
        self.assertEqual(self.state()["last_checked_at"], checked_at)
        self.assertIsNone(self.state()["pending_event"])
        self.assertEqual(S_IMODE(self.state_path.stat().st_mode), 0o600)
        self.assertEqual(S_IMODE(self.backup_path.stat().st_mode), 0o600)
        self.assertEqual(
            self.backup_path.read_bytes(), self.state_path.read_bytes()
        )
        return events

    def test_incident_lifecycle_in_separate_processes(self):
        recovered = "2026-01-01T00:17:00Z"
        failed = "2026-01-01T00:19:00Z"
        cases = (
            (0, FIRST, OK_BYTES, 0, "ok", [], False),
            (15, FIRST, OK_BYTES, 0, "stale", ["fault"], True),
            (16, FIRST, OK_BYTES, 0, "stale", [], True),
            (17, recovered, OK_BYTES, 0, "ok", ["recovered"], False),
            (18, recovered, OK_BYTES, 0, "awaiting_update", [], False),
            (19, failed, FAILURE, 1, "checker_failed", ["fault"], True),
        )
        ids = []
        for tick, stamp, output, code, status, kinds, incident in cases:
            with self.subTest(tick=tick):
                events = self.assert_process_observation(
                    tick, stamp, output, code, status, kinds
                )
                self.assertIs(self.state()["incident_open"], incident)
                self.assertEqual(self.state()["schema_version"], 1)
                ids.extend(event["event_id"] for event in events)
        self.assertEqual(len(set(ids)), 3)

    def test_restart_replays_pending_event_before_rejecting_older_clock(self):
        tick = "2026-01-01T00:01:00Z"
        interrupted = self.run_observation(
            tick, FIRST, FAILURE, 1, mode="interrupt"
        )
        self.assertEqual(interrupted.returncode, 71)
        sent = json.loads(interrupted.stdout)
        self.assertEqual(self.state()["pending_event"], sent)
        restarted = self.run_observation(FIRST, FIRST, OK_BYTES, 0)
        restarted.check_returncode()
        status, events = json.loads(restarted.stdout)
        self.assertEqual(status, "alert_observation_out_of_order")
        self.assertEqual(events, [sent])
        self.assertEqual(self.state()["last_observed_at"], tick)
        self.assertTrue(self.state()["incident_open"])
        self.assertIsNone(self.state()["pending_event"])

    def test_out_of_order_same_second_success_cannot_recover_after_restart(
        self,
    ):
        now = "2026-01-01T00:02:00Z"
        same_second = "2026-01-01T00:01:00Z"
        cases = (
            (2, same_second, FAILURE, 1, "checker_failed", ["fault"], True),
            (1, same_second, OK_BYTES, 0, "awaiting_update", [], True),
            (None, now, OK_BYTES, 0, "awaiting_update", [], True),
            (3, FIRST, OK_BYTES, 0, "ok", ["recovered"], False),
        )
        for seq, stamp, output, code, expected, kinds, incident in cases:
            with self.subTest(sequence=seq):
                completed = self.run_observation(
                    now, stamp, output, code, run_sequence=seq
                )
                completed.check_returncode()
                status, events = json.loads(completed.stdout)
                self.assertEqual(status, expected)
                self.assertEqual([event["kind"] for event in events], kinds)
                self.assertIs(self.state()["incident_open"], incident)
                self.assertEqual(
                    self.state()["last_run_sequence"], max(2, seq or 0)
                )

    def test_pending_id_survives_sink_failure_and_replay(self):
        message = "fixture-credential-value"
        self.observe(receipt_for(OK_BYTES), OK_BYTES)

        def lose_ack(event):
            self.sink(event)
            raise OSError(message)

        with self.assertNoLogs(LOGGER, level="INFO"):
            with self.assertRaisesRegex(
                AlertMonitorError, "^alert_sink_failed$"
            ):
                self.observe(None, None, sink=lose_ack)
        pending = self.state()["pending_event"]
        self.assertEqual(pending, next(iter(self.sink.events.values())))
        self.assertTrue(self.state()["incident_open"])
        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.observe(None, None)
        self.assertEqual(len(self.sink.events), 1)
        self.assertIn(pending["event_id"], logs.output[0])
        self.assertNotIn(message, "\n".join(logs.output))
        self.assertIsNone(self.state()["pending_event"])

    def test_repairs_empty_and_oversized_alert_state_copies(self):
        self.observe(receipt_for(OK_BYTES), OK_BYTES)
        self.state_path.write_bytes(b"")
        self.backup_path.write_bytes(b"x" * (64 * 1024 + 1))

        with self.assertLogs(LOGGER, level="WARNING"):
            self.assertEqual(
                "heartbeat_missing", self.observe(None, None).status
            )

        self.assertEqual(
            self.state_path.read_bytes(), self.backup_path.read_bytes()
        )
        self.assertTrue(self.state()["incident_open"])
        self.assertEqual(1, len(self.sink.events))
        self.assertEqual(
            {self.state_path.name, self.backup_path.name},
            {path.name for path in self.state_root.iterdir()},
        )

    def test_replays_intact_pending_event_after_primary_event_corruption(self):
        def offline(_event):
            raise OSError()

        with self.assertRaisesRegex(AlertMonitorError, "^alert_sink_failed$"):
            self.observe(None, None, sink=offline)
        state = self.state()
        original = state["pending_event"].copy()
        state["pending_event"]["frontend_revision"] = "fixture-secret"
        self.state_path.write_text(json.dumps(state))
        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.assertEqual(
                self.observe(None, None).status, "heartbeat_missing"
            )
        self.assertEqual(list(self.sink.events.values()), [original])
        self.assertEqual(
            logs.records[0].getMessage(),
            "frontend_monitor_reset file=alert-state.json reason=invalid",
        )
        self.assertNotIn("fixture-secret", "\n".join(logs.output))
        self.assertIsNone(self.state()["pending_event"])

    def test_damage_without_a_surviving_state_needs_a_new_ordering_baseline(
        self,
    ):
        failure = receipt_for(FAILURE, exit_code=1, run_sequence=3)
        self.assertEqual(
            self.observe(failure, FAILURE).status, "checker_failed"
        )
        self.backup_path.unlink()
        self.state_path.write_bytes(b"{")

        success = receipt_for(OK_BYTES, run_sequence=2)
        self.assertEqual(
            self.observe(success, OK_BYTES).status, "awaiting_update"
        )
        self.assertTrue(self.state()["ordering_lost"])
        self.assertEqual(
            [e["kind"] for e in self.sink.events.values()], ["fault"]
        )

    def test_replay_revalidates_revision_fields_before_sink_and_info(self):
        self.observe(None, None)

        def offline(_event):
            raise OSError()

        pins = {key: OK[key] for key in ("frontend_revision", "api_revision")}
        tick = "2026-01-01T00:01:00Z"
        stamp = receipt_for(OK_BYTES, checked_at=tick)
        with self.assertRaisesRegex(AlertMonitorError, "^alert_sink_failed$"):
            self.observe(
                stamp, OK_BYTES, tick, sink=offline, verified_revisions=pins
            )
        state = self.state()
        del state["runs"]
        pending = state["pending_event"]
        secret = "d" * 40
        pending["frontend_revision"] = secret
        self.state_path.write_text(json.dumps(state))
        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.observe(stamp, OK_BYTES, tick, verified_revisions=pins)

        self.assertEqual(
            self.sink.events[pending["event_id"]],
            {
                **pending,
                "frontend_revision": "unknown",
                "api_revision": OK["api_revision"],
            },
        )
        self.assertEqual(
            json.loads(logs.records[0].getMessage()),
            self.sink.events[pending["event_id"]],
        )
        self.assertNotIn(secret, self.state_path.read_text())

    def test_state_busy_and_out_of_order_are_fixed_errors(self):
        self.observe(None, None, "2026-01-01T00:01:00Z")
        state = self.state()
        fd = os.open(self.state_root, os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with self.assertRaisesRegex(AlertMonitorError, "^alert_state_busy$"):
            self.observe(None, None)
        fcntl.flock(fd, fcntl.LOCK_UN)
        with self.assertRaisesRegex(
            AlertMonitorError, "^alert_observation_out_of_order$"
        ):
            self.observe(None, None)
        self.assertEqual(self.state(), state)
        self.assertEqual(len(self.sink.events), 1)

    def test_events_logs_and_state_project_only_approved_fields(self):
        private = {
            "query": "fixture raw query text",
            "credential": "d" * 40,
            "origin": "https://private.example.test",
            "upstream": "192.0.2.44",
            "path": "/" + "fixture-only/settings.json",
            "internal_config": "fixture-private-config",
        }
        ok = json.dumps(
            {
                **OK,
                **private,
                "api_revision": private["credential"],
                "runtime": private,
                "gpu": "ok",
                "storage": "ok",
            }
        ).encode()
        failure = json.dumps(private).encode()
        stamp = "2026-01-01T00:01:00Z"
        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.observe(receipt_for(failure, exit_code=1), failure)
            self.observe(
                receipt_for(ok, checked_at=stamp),
                ok,
                stamp,
                verified_revisions={
                    key: OK[key]
                    for key in ("frontend_revision", "api_revision")
                },
            )
        fault, recovered = self.sink.events.values()
        expected = {
            "schema_version": 1,
            "event_id": recovered["event_id"],
            "kind": "recovered",
            "status": "ok",
            "observed_at": stamp,
            "checked_at": stamp,
            "exit_code": 0,
            "frontend_revision": OK["frontend_revision"],
            "api_revision": "unknown",
            "frontend": "ok",
            "upstream_tls": "ok",
            "gpu": "unknown",
            "storage": "unknown",
        }
        self.assertEqual(recovered, expected)
        self.assertEqual(fault.keys(), expected.keys())
        for key in ("frontend", "upstream_tls", "gpu", "storage"):
            self.assertEqual(fault[key], "unknown")
        self.assertEqual(
            [
                json.loads(record.getMessage())
                for record in logs.records
                if record.levelname == "INFO"
            ],
            [fault, recovered],
        )
        surfaces = (
            json.dumps([fault, recovered]),
            "\n".join(logs.output),
            self.state_path.read_text(),
        )
        for public in surfaces:
            for forbidden in (
                *private.values(),
                sha256(ok).hexdigest(),
                sha256(failure).hexdigest(),
                str(self.state_root),
            ):
                self.assertNotIn(forbidden, public)
