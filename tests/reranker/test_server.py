"""Check HTTP handling, slot ownership and the watchdog."""

import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.reranker import contract, server
from depositarai.reranker.server import InferenceSlot

from .fixtures import HTTPFixture


class InferenceSlotTests(unittest.TestCase):
    def test_idle_slot_rejects_an_expired_wait_deadline(self):
        slot = InferenceSlot()
        self.assertFalse(slot.acquire(deadline=time.monotonic() - 1))
        self.assertFalse(slot.locked())

    def test_cpu_watchdog_allows_the_full_request_and_one_second(self):
        handler = server.Handler.__new__(server.Handler)
        handler.server = SimpleNamespace(
            inference=InferenceSlot(), lock_wait=contract.LOCK_WAIT_S
        )
        with (
            patch.object(handler, "_disconnected", return_value=False),
            patch.object(server, "REQUEST_DEADLINE_S", 60),
            patch.object(server.threading, "Timer") as timer,
            handler._claim_batch(float("inf"), first=True),
        ):
            self.assertEqual(timer.call_args.args[0], 61)


class HTTPTests(HTTPFixture):
    def test_model_only_returns_permutation_and_errors_are_sanitized(self):
        raw = json.dumps({"query": "find data", "passages": ["one", "two"]})
        self.assertEqual(
            self.request(raw), (200, contract.rank_scores([1, 2]))
        )
        self.ranker._score_batch.side_effect = RuntimeError("secret detail")
        status, value = self.request(raw)
        self.assertEqual(status, 503)
        self.assertNotIn("secret", str(value))
        self.assertFalse(self.server.inference.locked())

    def test_invalid_requests_do_not_invoke_model(self):
        for raw in (
            '{"query":"a","query":"b","passages":["x"]}',
            '{"query":NaN}',
            json.dumps(
                {
                    "query": "x",
                    "passages": ["y"],
                    "url": "https://evil.invalid",
                }
            ),
        ):
            self.assertEqual(self.request(raw)[0], 400)
        self.assertEqual(self.request("{}", "/api/chat")[0], 404)
        self.assertEqual(
            self.request("{}", headers={"Content-Type": "text/plain"})[0], 400
        )
        self.ranker._score_batch.assert_not_called()

    def test_a_body_over_one_mebibyte_is_refused_from_its_length(self):
        raw = json.dumps({"query": "x", "passages": ["y"]})
        self.assertEqual(200, self.request(raw.ljust(1048576))[0])
        self.ranker._score_batch.reset_mock()
        # Send only the headers: the server must answer without the body.
        headers = {
            "Content-Type": "application/json",
            "Content-Length": "1048577",
        }
        self.assertEqual(400, self.request("", headers=headers)[0])
        self.ranker._score_batch.assert_not_called()

    def in_background(self, raw):
        """Send ``raw`` from another thread; join it for the reply."""
        executor = self.enterContext(ThreadPoolExecutor(max_workers=1))
        reply = executor.submit(self.request, raw)
        return lambda: reply.result(timeout=5)

    def test_busy_after_the_bounded_wait_keeps_the_existing_slot(self):
        self.server.lock_wait = 0.2
        raw = json.dumps({"query": "x", "passages": ["y"]})
        with self.server.inference:
            started = time.monotonic()
            self.assertEqual(self.request(raw), (503, {"error": "busy"}))
            self.assertGreaterEqual(time.monotonic() - started, 0.2)
            self.assertTrue(self.server.inference.locked())
        self.ranker._score_batch.assert_not_called()

    def test_concurrent_request_waits_for_the_running_ranking(self):
        self.server.inference = ObservedLock()
        entered, finish = threading.Event(), threading.Event()
        running, overlap = [], []

        def score(_query, passages, _deadline):
            overlap.append(bool(running))
            running.append(True)
            if len(overlap) == 1:
                entered.set()
                self.assertTrue(finish.wait(5))
            running.pop()
            return [1] * len(passages)

        self.ranker._score_batch.side_effect = score
        raw = json.dumps({"query": "find data", "passages": ["one", "two"]})
        first = self.in_background(raw)
        try:
            self.assertTrue(entered.wait(3))
            second = self.in_background(raw)
            # The second request reached the held GPU slot before it was freed.
            self.assertTrue(self.server.inference.contended.wait(3))
        finally:
            finish.set()
        self.assertEqual(first()[0], 200)
        self.assertEqual(second(), (200, contract.rank_scores([1, 1])))
        self.assertEqual(overlap, [False, False])

    def test_watchdog_is_armed_only_for_the_slot_holder(self):
        self.server.inference = ObservedLock()
        raw = json.dumps({"query": "find data", "passages": ["one", "two"]})
        with patch("depositarai.reranker.server.threading.Timer") as timer:
            with self.server.inference:
                reply = self.in_background(raw)
                self.assertTrue(self.server.inference.contended.wait(3))
                # Waiting for the slot is not GPU work.
                timer.assert_not_called()
            self.assertEqual(reply()[0], 200)
        self.assertEqual(timer.call_args.args[0], 9)
        self.assertEqual(timer.call_args.kwargs["args"], (70,))
        timer.return_value.start.assert_called_once()
        timer.return_value.cancel.assert_called_once()

    def test_watchdog_exits_when_admitted_inference_is_stuck(self):
        stuck = threading.Event()
        self.ranker._score_batch.side_effect = lambda *_, **_kwargs: (
            stuck.wait(5) and {}
        )
        real_timer = threading.Timer

        def shortened(_interval, function, args):
            return real_timer(0.1, function, args=args)

        with (
            patch("depositarai.reranker.server.threading.Timer", shortened),
            patch("depositarai.reranker.server.os._exit") as exit_process,
        ):
            # The stand-in exit lets the stuck call return so the test ends.
            exit_process.side_effect = lambda _code: stuck.set()
            status, _ = self.request(
                json.dumps({"query": "find data", "passages": ["one"]})
            )
        exit_process.assert_called_once_with(70)
        self.assertEqual(status, 503)
        self.assertFalse(self.server.inference.locked())


class ObservedLock(InferenceSlot):
    """The GPU lock, noting when a request has to wait for it."""

    def __init__(self):
        super().__init__()
        self.contended = threading.Event()

    def acquire(self, **kwargs):
        if self.locked():
            self.contended.set()
        return super().acquire(**kwargs)
