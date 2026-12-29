"""Check how retrieval filters candidates and refuses inconsistent evidence."""

from depositarai.api.shared.backend import BackendTimeout
from depositarai.reranker.contract import rank_scores
from tests.api.retrieval.fixtures.ranking import CSV, RetrievalCase
from tests.support.dataset_fixtures import CONDITIONS, IDS, report


class RetrievalTests(RetrievalCase):
    async def test_filter_before_rerank_top_k_and_no_model_selection(self):
        self.backend.retrieval = report("氣候", count=3, conditions=CONDITIONS)
        self.backend.states = {
            IDS[0]: "unknown",
            IDS[1]: "match",
            IDS[2]: "match",
        }
        self.backend.rerank["order"] = [2, 1, 0]
        result = await self.search(
            top_k=2,
            conditions={"time": {"start": "2025-01-01", "end": "2025-12-31"}},
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["candidate_count"], 3)
        self.assertEqual(
            result["condition_counts"],
            {"match": 2, "unknown": 1, "outside": 0, "not_checked": 0},
        )
        self.assertEqual(
            [c["dataset_id"] for c in result["cards"]], [IDS[2], IDS[1]]
        )
        self.assertEqual(
            [c["condition_status"] for c in result["cards"]],
            ["match", "match"],
        )
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            ["retrieve", "condition_states", "rerank"],
        )
        self.assertEqual(self.backend.calls[0][1]["top_k"], 20)
        self.assertEqual(self.backend.calls[0][1]["conditions"], CONDITIONS)
        self.assertEqual(result["filter_scope"], "index_prefilter")
        self.assertEqual(len(self.backend.calls[2][1]["passages"]), 3)
        self.assertNotIn("_condition_states", result)

    async def test_filter_failure_never_returns_unfiltered_cards(self):
        self.backend.state_error = BackendTimeout("PRIVATE")
        result = await self.search(conditions=CSV)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["cards"], [])
        self.assertIsNone(result["applied_conditions"])
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            ["retrieve", "condition_states"],
        )
        self.assertNotIn("PRIVATE", str(result))

    async def test_unknowns_and_prefilter_disagreement_fail_closed(self):
        self.backend.rerank = rank_scores([1.0] * 5)
        self.backend.states = dict.fromkeys(self.backend.states, "unknown")
        result = await self.search(conditions=CSV)
        self.assertEqual(len(result["cards"]), 5)
        self.assertTrue(
            all(c["condition_status"] == "unknown" for c in result["cards"])
        )
        self.assertEqual(
            [c["condition_parts"] for c in result["cards"]],
            [{"formats": "unknown"}] * 5,
        )
        self.assertIn("unknown_condition_results_retained", result["warnings"])
        self.backend.calls.clear()
        self.backend.states = dict.fromkeys(self.backend.states, "outside")
        result = await self.search(top_k=20, conditions=CSV)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["cards"], [])
        self.assertIn("condition_filter_unavailable", result["warnings"])
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            ["retrieve", "condition_states"],
        )
