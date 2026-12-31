"""The capacity report sums up its requests in numbers without their texts."""

import unittest

from depositarai.operations import capacity

TOKEN = "secret-session-token"


def sample(seconds, status=200, code="ok", **stages):
    return capacity.Sample("turn", 0.0, seconds, status, code, stages)


class SummaryTests(unittest.TestCase):
    def test_rates_percentiles_ratios_and_slowest_component(self):
        samples = [
            sample(n, queue=1000.0 * n, scope=300.0, search_rerank=900.0)
            for n in range(1, 11)
        ]
        samples += [sample(0.1, 429, "busy"), sample(0.1, 429, "busy")]
        # Plain searches when the line was full are not completed turns.
        samples += [sample(2.0, 200, "degraded", search_retrieve=40.0)] * 4
        summary = capacity.summarize(samples, 120)
        self.assertEqual(16, summary["turn_attempts"])
        self.assertEqual(10, summary["completed"])
        self.assertEqual(5.0, summary["non_degraded_replies_per_minute"])
        self.assertEqual(
            {"p50": 5, "p95": 10, "max": 10}, summary["latency_seconds"]
        )
        self.assertEqual(2, summary["rejected_429"])
        self.assertEqual(0.125, summary["rejected_429_ratio"])
        self.assertEqual(4, summary["degraded"])
        self.assertEqual(0.25, summary["degraded_ratio"])
        self.assertEqual(
            {"p50": 2.0, "p95": 2.0, "max": 2.0},
            summary["degraded_latency_seconds"],
        )
        self.assertEqual(
            {"200 degraded": 4, "200 ok": 10, "429 busy": 2},
            summary["outcomes"],
        )
        self.assertNotIn("search_retrieve", summary["server_stage_median_ms"])
        self.assertEqual(5500.0, summary["server_stage_median_ms"]["queue"])
        self.assertEqual("search_rerank", summary["slowest_stage"])

    def test_empty_run_has_no_latency(self):
        summary = capacity.summarize([], 60)
        self.assertEqual(0, summary["non_degraded_replies_per_minute"])
        self.assertIsNone(summary["latency_seconds"]["p50"])
        self.assertIsNone(summary["slowest_stage"])

    def test_untrusted_codes_and_stage_names_are_not_reported(self):
        value = {
            "error": {"code": "Token " + TOKEN},
            "result": {"timing_ms": {"x" * 41: 1, "nan": float("nan")}},
        }
        self.assertEqual("other", capacity._code(503, value, "turn"))
        self.assertEqual({}, capacity._stages(value, private_diagnostics=True))

    def test_a_summary_that_was_never_asked_for_says_why(self):
        for now, code in ((60, "cut"), (59, "interrupted")):
            client = capacity.Client(
                capacity.Site("https://search.example.test"),
                stop_at=60,
                budget=capacity.Budget(20),
                overview=True,
                clock=lambda now=now: now,
            )
            client.budget.halt.set()
            client._overview(0)
            with self.subTest(now=now):
                self.assertEqual(code, client.samples[0].code)
