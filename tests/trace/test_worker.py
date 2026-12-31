"""Exercise actual thread admission, stalled publication and withdrawal."""

import json
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai import private_io
from depositarai.trace import worker
from depositarai.trace.limits import TraceLimits
from depositarai.trace.store import TraceStore
from depositarai.trace.worker import TraceSink

from .fixtures import (
    IDENTIFIER,
    OTHER,
    event,
    overview_update,
)

STALL_SECONDS = 20


def wait_for(predicate, *, timeout=STALL_SECONDS):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("trace worker deadline exceeded")


class StalledWrite:
    """Hold the worker inside a store call until the test releases it.

    A caller that waits for the write returns only after `finished` is set.
    """

    def __init__(self, original):
        self.original = original
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def __call__(self, *args, **options):
        self.entered.set()
        self.release.wait(STALL_SECONDS)
        self.finished.set()
        return self.original(*args, **options)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = (
            Path(self.enterContext(tempfile.TemporaryDirectory())) / "traces"
        )
        self.sink = TraceSink(self.root)
        self.addCleanup(self.sink.close)

    def wait_for_capture(self):
        wait_for(
            lambda: (
                self.sink.status(IDENTIFIER)["capture_status"] == "captured"
            )
        )

    def wait_for_deletion(self):
        wait_for(
            lambda: (
                self.sink.status(IDENTIFIER)["deletion_status"] == "complete"
            )
        )

    def test_extending_a_reservation_preserves_the_capture_fence(self):
        sink = TraceSink(Path("fixture"))
        identifier = "a" * 32
        self.assertEqual("ready", sink.reserve(identifier, 1))
        session = sink._sessions[identifier]
        session.accepted = 2
        sink.extend_reservation(identifier, 1801)
        self.assertEqual(1801, session.expires)
        self.assertEqual(2, session.accepted)
        session.deletion_status = "pending"
        sink.extend_reservation(identifier, 3601)
        self.assertEqual(1801, session.expires)
        self.assertEqual("pending", session.deletion_status)

    def test_no_sink_has_no_payload_or_disk_side_effect(self):
        disabled = TraceSink(None)
        disabled.start()
        self.assertEqual(disabled.enqueue(event()), "disabled")
        self.assertEqual(disabled.revoke(IDENTIFIER, 1), "complete")
        self.assertFalse(self.root.exists())

    def test_writer_freezes_payload_then_seals_only_on_healthy_close(self):
        value = event()
        self.assertEqual(self.sink.enqueue(value), "queued")
        value["input"]["query"] = "later mutation"
        self.sink.start()
        self.wait_for_capture()
        self.assertFalse(self.sink.store.export(IDENTIFIER)["complete"])
        self.sink.close()
        exported = self.sink.store.export(IDENTIFIER)
        self.assertTrue(exported["complete"])
        self.assertEqual(
            exported["events"][0]["input"]["query"], "climate 2024 CSV"
        )

    def test_oversize_replay_is_omitted_from_an_otherwise_valid_event(self):
        value = event()
        without = event()
        without["output"]["search"]["rerank_replay"] = None
        without["unavailable_trace"].append("reranker_replay")
        cap = len(private_io.canonical(without))
        sink = TraceSink(
            self.root, replace(TraceLimits(), max_event_bytes=cap)
        )
        self.addCleanup(sink.close)
        self.assertGreater(len(private_io.canonical(value)), cap)
        self.assertEqual("queued", sink.enqueue(value))
        sink.start()
        wait_for(
            lambda: sink.status(IDENTIFIER)["capture_status"] == "captured"
        )
        sink.close()
        self.assertEqual([without], sink.store.export(IDENTIFIER)["events"])

    def test_queue_count_rejects_payload_but_persists_gap(self):
        self.sink = TraceSink(self.root, replace(TraceLimits(), queue_items=1))
        self.assertEqual(self.sink.enqueue(event()), "queued")
        self.assertEqual(self.sink.enqueue(event(2)), "queue_full")
        self.sink.start()
        wait_for(
            lambda: (
                self.sink.status(IDENTIFIER)["capture_status"] == "incomplete"
            )
        )
        self.sink.close()
        exported = self.sink.store.export(IDENTIFIER)
        self.assertFalse(exported["complete"])
        self.assertEqual(
            exported["manifest"]["gaps"], [{"turn": 2, "status": "queue_full"}]
        )
        self.assertEqual(len(exported["events"]), 1)
        self.assertEqual(
            self.sink.status(IDENTIFIER)["capture_status"], "incomplete"
        )

    def test_a_later_success_cannot_hide_an_already_written_gap(self):
        self.sink.enqueue(event())
        self.sink.start()
        self.wait_for_capture()
        self.sink.note_gap(IDENTIFIER, 0, 2, "queue_full")
        # The writer drains pending gaps before the next queued event.
        self.assertEqual(self.sink.enqueue(event(3)), "queued")
        self.sink.close()
        self.assertEqual(
            self.sink.store.export(IDENTIFIER)["manifest"]["gaps"],
            [{"turn": 2, "status": "queue_full"}],
        )
        self.assertEqual(
            self.sink.status(IDENTIFIER)["capture_status"], "incomplete"
        )

    def test_queue_byte_oversize_and_registry_limits(self):
        limits = replace(TraceLimits(), queue_bytes=1, max_sessions=1)
        sink = TraceSink(self.root, limits)
        self.assertEqual(sink.enqueue(event()), "queue_full")
        self.assertEqual(
            sink.enqueue(event(identifier=OTHER)), "session_limit"
        )
        first = event()
        budget = len(private_io.canonical(first))
        sink = TraceSink(self.root, replace(TraceLimits(), queue_bytes=budget))
        self.assertEqual(sink.enqueue(first), "queued")
        self.assertEqual(sink.enqueue(event(identifier=OTHER)), "queue_full")
        sink = TraceSink(self.root, replace(TraceLimits(), max_event_bytes=1))
        self.assertEqual(sink.enqueue(event()), "oversize")
        self.assertEqual(sink.status(IDENTIFIER)["capture_status"], "oversize")

    def test_turn_budget_includes_queued_turns_but_not_their_overviews(self):
        sink = TraceSink(self.root, replace(TraceLimits(), max_turns=1))
        first = event()
        self.assertEqual("queued", sink.enqueue(first))
        self.assertEqual(
            "queued", sink.enqueue_overview(overview_update(first))
        )
        self.assertEqual("session_limit", sink.enqueue(first))
        self.assertEqual(
            "session_limit", sink.enqueue(event(2, identifier=OTHER))
        )

    def test_note_gap_without_data_queue_and_wrong_epoch_fenced(self):
        self.assertEqual("revoked", self.sink.enqueue({**event(), "epoch": 1}))
        self.assertEqual(
            self.sink.note_gap(IDENTIFIER, 0, 1, "projection_invalid"),
            "projection_invalid",
        )
        self.assertEqual(
            self.sink.note_gap(IDENTIFIER, 1, 2, "queue_full"), "revoked"
        )
        self.sink.start()
        wait_for(lambda: (self.root / IDENTIFIER / "manifest.json").exists())
        self.sink.close()
        exported = self.sink.store.export(IDENTIFIER)
        self.assertFalse(exported["complete"])
        self.assertEqual(exported["events"], [])
        self.assertEqual(
            exported["manifest"]["gaps"][0]["status"], "projection_invalid"
        )

    def test_late_overview_gap_cannot_reopen_an_operator_deleted_turn(self):
        self.sink.enqueue(event())
        self.sink.start()
        self.wait_for_capture()
        self.assertTrue(TraceStore(self.root).delete(IDENTIFIER))
        self.sink.note_gap(IDENTIFIER, 0, 1, "projection_invalid")
        self.sink.close()
        self.assertFalse((self.root / IDENTIFIER).exists())

    def test_withdraw_fences_inflight_overview_update_and_deletes_turn(self):
        entered, release = threading.Event(), threading.Event()
        value = event()
        overview = overview_update(value)
        original = self.sink.store.attach_overview

        def stalled(value, *, allowed):
            entered.set()
            self.assertTrue(release.wait(STALL_SECONDS))
            return original(value, allowed=allowed)

        with patch.object(self.sink.store, "attach_overview", stalled):
            self.assertEqual("queued", self.sink.enqueue(value))
            self.assertEqual("queued", self.sink.enqueue_overview(overview))
            self.sink.start()
            try:
                self.assertTrue(entered.wait(STALL_SECONDS))
                self.assertEqual("pending", self.sink.revoke(IDENTIFIER, 1))
                self.assertEqual(
                    "revoked", self.sink.enqueue_overview(overview)
                )
                self.assertEqual(
                    "pending", self.sink.status(IDENTIFIER)["deletion_status"]
                )
            finally:
                release.set()
            self.wait_for_deletion()
        self.assertFalse((self.root / IDENTIFIER).exists())

    def test_revoke_cancels_queue_and_fences_item_before_publication(self):
        write = StalledWrite(self.sink.store.append)
        with patch.object(self.sink.store, "append", write):
            self.sink.enqueue(event())
            self.sink.enqueue(event(2))
            self.sink.start()
            self.assertTrue(write.entered.wait(STALL_SECONDS))
            self.assertEqual(self.sink.revoke(IDENTIFIER, 1), "pending")
            self.assertFalse(write.finished.is_set())
            self.assertEqual(self.sink.enqueue(event(2)), "revoked")
            self.assertEqual(
                "revoked", self.sink.enqueue({**event(2), "epoch": 1})
            )
            self.assertEqual(
                self.sink.status(IDENTIFIER)["deletion_status"], "pending"
            )
            write.release.set()
            self.wait_for_deletion()
        self.assertFalse((self.root / IDENTIFIER).exists())
        self.assertEqual(
            self.sink.status(IDENTIFIER)["capture_status"], "revoked"
        )

    def test_already_entered_publication_keeps_pending_until_removed(self):
        original = private_io.write_file
        write = StalledWrite(original)

        def publishing(fd, name, raw, **kwargs):
            publish = write if name == "turn-001.json" else original
            return publish(fd, name, raw, **kwargs)

        with patch.object(private_io, "write_file", publishing):
            self.sink.enqueue(event())
            self.sink.start()
            self.assertTrue(write.entered.wait(STALL_SECONDS))
            self.assertEqual(self.sink.revoke(IDENTIFIER, 1), "pending")
            self.assertFalse(write.finished.is_set())
            self.assertEqual(
                self.sink.status(IDENTIFIER)["deletion_status"], "pending"
            )
            write.release.set()
            self.wait_for_deletion()
        self.assertFalse((self.root / IDENTIFIER).exists())

    def test_full_queue_still_accepts_revoke_control(self):
        sink = TraceSink(self.root, replace(TraceLimits(), queue_items=1))
        self.assertEqual(sink.enqueue(event()), "queued")
        self.assertEqual(sink.revoke(IDENTIFIER, 1), "pending")
        sink.start()
        wait_for(
            lambda: sink.status(IDENTIFIER)["deletion_status"] == "complete"
        )
        sink.close()
        self.assertFalse((self.root / IDENTIFIER).exists())

    def assert_failures(self, logs, *steps):
        self.assertEqual(
            [
                {
                    "event": "shared_search_failed",
                    "request_id": None,
                    "schema_version": 1,
                    "step": step,
                    "kind": "OSError",
                }
                for step in steps
            ],
            [json.loads(record.getMessage()) for record in logs.records],
        )

    def test_delete_failure_is_honest_and_repeated_revoke_retries(self):
        self.sink.enqueue(event())
        self.sink.start()
        self.wait_for_capture()
        with (
            patch.object(
                self.sink.store, "delete", side_effect=OSError("private")
            ),
            self.assertLogs("depositarai.trace.worker") as logs,
        ):
            for epoch in (1, 2):
                self.assertEqual(
                    self.sink.revoke(IDENTIFIER, epoch), "pending"
                )
                wait_for(
                    lambda: (
                        self.sink.status(IDENTIFIER)["deletion_status"]
                        == "unavailable"
                    )
                )
            wait_for(lambda: len(logs.records) == 2)
            self.assertTrue((self.root / IDENTIFIER).exists())
        # The operator learns of each deletion that failed.
        self.assert_failures(logs, "delete", "delete")
        self.assertEqual(self.sink.revoke(IDENTIFIER, 3), "pending")
        self.wait_for_deletion()
        self.assertEqual(self.sink.revoke(IDENTIFIER, 4), "complete")

    def test_disk_failure_and_failed_gap_never_seal_old_prefix(self):
        self.sink.enqueue(event())
        self.sink.start()
        self.wait_for_capture()
        original = self.sink.store.gap
        failed = threading.Event()
        saved = threading.Event()

        def retry(*args, **kwargs):
            if not failed.is_set():
                failed.set()
                raise OSError("private")
            original(*args, **kwargs)
            if args[1] == 3:
                saved.set()

        with (
            patch.object(self.sink.store, "append", side_effect=OSError()),
            patch.object(self.sink.store, "gap", retry),
            self.assertLogs("depositarai.trace.worker") as logs,
        ):
            self.sink.enqueue(event(2))
            self.assertTrue(failed.wait(STALL_SECONDS))
            wait_for(lambda: not self.sink._healthy)
            self.assertEqual("unavailable", self.sink.enqueue(event(3)))
            self.assertTrue(saved.wait(STALL_SECONDS))
            self.sink.close()
        exported = self.sink.store.export(IDENTIFIER)
        self.assertFalse(exported["complete"])
        self.assertFalse(exported["manifest"]["sealed"])
        self.assertEqual(
            [2, 3], [row["turn"] for row in exported["manifest"]["gaps"]]
        )
        # The failed gap belongs to the failure that is in the log already.
        self.assert_failures(logs, "event")

    def test_a_gap_that_cannot_be_written_gives_its_slot_back(self):
        limits = replace(TraceLimits(), max_sessions=1, max_total_bytes=1)
        sink = TraceSink(self.root, limits)
        store = TraceStore(self.root, limits)
        with patch("depositarai.trace.worker.time.monotonic") as clock:
            clock.return_value = 0
            sink.note_gap(IDENTIFIER, 0, 1, "projection_invalid")
            for now in (0, limits.ttl_seconds + 1):
                clock.return_value = now
                operation, value = sink._next()
                self.assertEqual("gaps", operation)
                with self.assertRaisesRegex(ValueError, "trace_gap_capacity"):
                    sink._perform(store, operation, value)
                sink._failure(operation, value)
            sink._maintenance(store)
            self.assertEqual("ready", sink.reserve(OTHER, now + 1))

    def test_maintenance_preserves_queued_gaps_across_expiry(self):
        with patch(
            "depositarai.trace.worker.time.monotonic", return_value=-1e9
        ):
            self.sink.note_gap(IDENTIFIER, 0, 1, "projection_invalid")
        store = self.sink.store
        with patch.object(store, "gap", wraps=store.gap) as gap:
            self.sink.start()
            wait_for(
                lambda: (self.root / IDENTIFIER / "manifest.json").exists()
            )
            self.sink.close()
            gap.assert_called_once()
        record = store.export(IDENTIFIER)
        self.assertEqual(record["manifest"]["gaps"][0]["turn"], 1)

    def test_shutdown_and_queue_budget_include_stalled_inflight_item(self):
        sink = TraceSink(
            self.root,
            replace(TraceLimits(), queue_items=1, shutdown_seconds=0.05),
        )
        write = StalledWrite(sink.store.append)
        with patch.object(sink.store, "append", write):
            sink.enqueue(event())
            sink.start()
            self.assertTrue(write.entered.wait(STALL_SECONDS))
            self.assertEqual(sink.enqueue(event(2)), "queue_full")
            sink.close()
            self.assertFalse(write.finished.is_set())
            write.release.set()
            sink._thread.join(STALL_SECONDS)
            self.assertFalse(sink._thread.is_alive())
        self.assertFalse(sink.store.export(IDENTIFIER)["complete"])

    def test_unknown_ready_and_idle_never_fake_disk_recovery(self):
        self.assertEqual(
            self.sink.status(IDENTIFIER)["capture_status"], "ready"
        )
        with patch.object(
            self.sink.store, "prune", side_effect=OSError("private")
        ):
            self.sink.start()
            wait_for(lambda: not self.sink._healthy)
            self.sink._maintenance(self.sink.store)
            self.assertEqual(
                self.sink.status(IDENTIFIER)["capture_status"], "unavailable"
            )

    @contextmanager
    def stalled_seal(self, *, expire: bool):
        """Capture one event, then hold the worker while it seals the trace."""
        self.sink.enqueue(event())
        self.sink.start()
        self.wait_for_capture()
        original = private_io.write_file
        write = StalledWrite(original)

        def sealing(fd, name, raw, **kwargs):
            seals = name == "manifest.json" and json.loads(raw)["sealed"]
            save = write if seals else original
            return save(fd, name, raw, **kwargs)

        now = time.monotonic()

        def wait_for_seal(timeout: float):
            nonlocal now
            self.assertEqual(timeout, 0.05 if expire else 0.5)
            self.assertTrue(write.entered.wait(STALL_SECONDS))
            if expire:
                now += timeout

        thread = self.sink._thread
        store = self.sink.store
        with (
            patch.object(store, "seal", wraps=store.seal) as seal,
            patch.object(private_io, "write_file", sealing),
            patch.object(
                worker, "time", SimpleNamespace(monotonic=lambda: now)
            ),
        ):
            try:
                with patch.object(thread, "join", wait_for_seal):
                    self.sink.close(0.05 if expire else 0.5)
                self.assertTrue(write.entered.is_set())
                yield write
            finally:
                write.release.set()
                thread.join(STALL_SECONDS)
                self.assertFalse(thread.is_alive())
            seal.assert_called_once()

    def test_stalled_seal_keeps_marker_after_bounded_close_expires(self):
        with self.stalled_seal(expire=True) as write:
            self.assertFalse(write.finished.is_set())
        exported = self.sink.store.export(IDENTIFIER)
        self.assertFalse(exported["complete"])
        self.assertTrue((self.root / IDENTIFIER / ".unsealed.json").exists())

    def test_withdraw_during_seal_returns_to_priority_deletion(self):
        with self.stalled_seal(expire=False):
            self.assertEqual(self.sink.revoke(IDENTIFIER, 1), "pending")
            self.assertEqual(
                self.sink.status(IDENTIFIER)["deletion_status"], "pending"
            )
        self.wait_for_deletion()
        self.assertFalse((self.root / IDENTIFIER).exists())
