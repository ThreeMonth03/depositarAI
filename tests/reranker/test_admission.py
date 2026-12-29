"""Check batch budgets and recovery after slow inference."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.reranker import contract

from .fixtures import HTTPFixture, batch_clock


class HTTPTests(HTTPFixture):
    def rank_before(self, passages, deadline):
        return self.request(
            json.dumps({"query": "fixture", "passages": passages}),
            headers={
                "Content-Type": "application/json",
                contract.DEADLINE_HEADER: str(int(deadline * 1000)),
            },
        )

    def test_cold_batch_admission_reserves_inference_time(self):
        batch_clock(self)
        self.assertEqual(
            self.rank_before(["one"], 100.5), (504, {"error": "timeout"})
        )
        self.ranker._score_batch.assert_not_called()
        self.assertFalse(self.server.inference.locked())

    def test_request_admission_checks_every_batch_after_slot_wait(self):
        clock = batch_clock(self)
        slot = self.server.inference
        acquire = slot.acquire

        def acquire_after_wait(**kwargs):
            claimed = acquire(**kwargs)
            clock.now += 0.5
            return claimed

        with patch.object(slot, "acquire", side_effect=acquire_after_wait):
            # Two full batches and a tail need 2.25 s, with 2 s left at entry.
            self.assertEqual(
                self.rank_before(["one"] * 9, 102.5),
                (504, {"error": "timeout"}),
            )
        self.ranker._score_batch.assert_not_called()
        self.assertFalse(slot.locked())

    def test_next_batch_uses_measured_inference_time(self):
        clock = batch_clock(self)

        def score(_query, documents, _deadline):
            clock.now += 1.0
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.assertEqual(
            self.rank_before(["one"] * 8, 101.875), (504, {"error": "timeout"})
        )
        self.ranker._score_batch.assert_called_once()
        self.assertFalse(self.server.inference.locked())

    def test_request_admission_uses_measured_inference_time(self):
        clock = batch_clock(self)

        def score(_query, documents, _deadline):
            clock.now += 1.0
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.assertEqual(
            self.rank_before(["one"] * 4, 101.125),
            (200, contract.rank_scores([1] * 4)),
        )
        self.ranker._score_batch.reset_mock()
        self.assertEqual(
            self.rank_before(["two"] * 8, 102.875), (504, {"error": "timeout"})
        )
        self.ranker._score_batch.assert_not_called()
        self.assertFalse(self.server.inference.locked())

    def measure_slow_batch(self):
        clock = batch_clock(self)
        timing = SimpleNamespace(elapsed=1.375)

        def score(_query, documents, _deadline):
            clock.now += timing.elapsed
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.assertEqual(
            self.rank_before(["one"] * 4, clock.now + 6),
            (200, contract.rank_scores([1] * 4)),
        )
        self.ranker._score_batch.reset_mock()
        return clock, timing

    def test_sustained_request_rejection_allows_one_recovery_probe(self):
        clock, timing = self.measure_slow_batch()
        timing.elapsed = 0.125
        passages = ["one"] * 20
        timeout = (504, {"error": "timeout"})
        first_rejection = clock.now

        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        clock.now = first_rejection + 29
        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        self.ranker._score_batch.assert_not_called()

        clock.now = first_rejection + 30
        self.assertEqual(
            self.rank_before(passages, clock.now + 6),
            (200, contract.rank_scores([1] * 20)),
        )
        self.assertEqual(self.ranker._score_batch.call_count, 5)
        # A single probe leaves the slow sample in the p95.
        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        self.assertEqual(self.ranker._score_batch.call_count, 5)
        self.assertFalse(self.server.inference.locked())

    def test_probe_still_checks_the_remaining_budget_before_each_batch(self):
        clock, _timing = self.measure_slow_batch()
        passages = ["one"] * 20
        timeout = (504, {"error": "timeout"})
        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        self.ranker._score_batch.assert_not_called()

        clock.now += 30
        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        self.assertEqual(self.ranker._score_batch.call_count, 4)
        self.assertFalse(self.server.inference.locked())

    def test_idle_ranker_recovers_when_the_slow_sample_expires(self):
        clock, timing = self.measure_slow_batch()
        timing.elapsed = 0.125
        passages = ["one"] * 20
        clock.now += 119
        self.assertEqual(
            self.rank_before(passages, clock.now + 6),
            (504, {"error": "timeout"}),
        )
        self.ranker._score_batch.assert_not_called()

        clock.now += 1
        self.assertEqual(
            self.rank_before(passages, clock.now + 6),
            (200, contract.rank_scores([1] * 20)),
        )
        self.assertEqual(self.ranker._score_batch.call_count, 5)

    def test_admitted_batch_keeps_the_slot_until_its_forward_returns(self):
        clock = batch_clock(self)

        def score(_query, documents, _deadline):
            clock.now += 2.0
            self.assertTrue(self.server.inference.locked())
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.assertEqual(
            self.rank_before(["one"] * 8, 101.625), (504, {"error": "timeout"})
        )
        self.ranker._score_batch.assert_called_once()
        self.assertFalse(self.server.inference.locked())
