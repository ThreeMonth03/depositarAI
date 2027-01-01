"""Check stream backpressure, failures and event settings."""

import json
import os
import unittest
from contextlib import contextmanager
from io import StringIO
from queue import ShutDown
from threading import Event
from unittest.mock import patch

from depositarai.http_server.app_events import (
    AppEventSink,
    configured_events,
)

from .fixtures import EVENT, records


@contextmanager
def drained(sink: AppEventSink):
    """Wait for the last drop report before reading the stream."""
    finished = Event()
    drain = sink._drain

    def write():
        try:
            drain()
        finally:
            finished.set()

    with patch.object(sink, "_drain", write), sink.running():
        yield
    assert finished.wait(20), "event writer never finished"


class BlockedStream(StringIO):
    def __init__(self):
        super().__init__()
        self.started = Event()
        self.release = Event()

    def write(self, value):
        self.started.set()
        self.release.wait()
        return super().write(value)


class AppEventTests(unittest.TestCase):
    def test_an_event_is_flushed_before_the_sink_closes(self):
        output = StringIO()
        sink = AppEventSink("bff", stream=output)
        with patch.object(output, "flush") as flush:
            sink._write(0, EVENT.fields(False))
            flush.assert_called_once()

    def test_the_queue_closes_when_the_sink_exits(self):
        sink = AppEventSink("bff", stream=StringIO())
        with sink.running():
            sink.submit(EVENT)
        with self.assertRaises(ShutDown):
            sink.queue.put_nowait((0, EVENT))

    def test_writer_backpressure_drops_without_waiting(self):
        output = BlockedStream()
        sink = AppEventSink("bff", capacity=2, stream=output)
        with drained(sink):
            sink.submit(EVENT)
            try:
                self.assertTrue(output.started.wait(20))
                put = sink.queue.put

                def nonblocking(item, block=True, timeout=None):
                    self.assertFalse(block)
                    put(item, block=False)

                with patch.object(sink.queue, "put", nonblocking):
                    for _ in range(7):
                        sink.submit(EVENT)
                self.assertEqual(sink.queue.qsize(), 2)
                self.assertEqual(sink.dropped, 5)
                self.assertFalse(output.release.is_set())
            finally:
                output.release.set()
        rows = records(output)
        self.assertEqual(sum(row["event"] == "feedback" for row in rows), 3)
        drop = [row for row in rows if row["event"] == "app_event_drops"][-1]
        self.assertEqual(drop["app_events_dropped_total"], 5)
        self.assertEqual(drop["queue_drops_total"], 5)

    def test_write_failures_count_toward_drops(self):
        output = StringIO()
        write = output.write

        def fail_event(value):
            if json.loads(value)["event"] == "feedback":
                raise OSError("synthetic stream failure")
            return write(value)

        with patch.object(output, "write", fail_event):
            sink = AppEventSink("bff", stream=output)
            with drained(sink):
                sink.submit(EVENT)
        (drop,) = records(output)
        self.assertEqual(drop["app_events_dropped_total"], 1)
        self.assertEqual(drop["write_failures_total"], 1)

    def test_failed_drop_report_is_retried_on_shutdown(self):
        output = StringIO()
        write = output.write
        attempts = []

        def fail_once(value):
            if json.loads(value)["event"] != "app_event_drops":
                return write(value)
            attempts.append(value)
            if len(attempts) == 1:
                raise OSError("stream unavailable")
            return write(value)

        sink = AppEventSink("bff", capacity=1, stream=output)
        sink.submit(EVENT)
        sink.submit(EVENT)
        # Drain the closed queue directly. The first report follows the
        # event, and only shutdown can trigger the second one.
        sink.queue.shutdown()
        with patch.object(output, "write", fail_once):
            sink._drain()
        self.assertEqual(0, sink.queue.unfinished_tasks)
        self.assertEqual(len(attempts), 2)
        _, drop = records(output)
        self.assertEqual(drop["queue_drops_total"], 1)
        self.assertEqual(drop["write_failures_total"], 0)

    def test_disable_and_raw_switches(self):
        with patch.dict(
            os.environ,
            {
                "DEPOSITAR_APP_EVENTS": "1",
                "DEPOSITAR_APP_EVENTS_RAW_TEXT": "1",
            },
        ):
            self.assertTrue(configured_events("api").keep_raw)
        with patch.dict(os.environ, {"DEPOSITAR_APP_EVENTS": "0"}):
            self.assertIsNone(configured_events("api"))
        with patch.dict(os.environ, {"DEPOSITAR_APP_EVENTS_RAW_TEXT": "yes"}):
            with self.assertRaises(ValueError):
                configured_events("api")
