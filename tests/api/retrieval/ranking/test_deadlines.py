"""Check the remaining budget for a worker and for a fresh ranking."""

from typing import Any

from depositarai.api.shared.backend import BackendTimeout
from depositarai.reranker.contract import MODEL_REVISION, rank_scores
from tests.api.retrieval.fixtures.ranking import (
    CSV,
    RetrievalCase,
    clock_for_request,
)
from tests.support.dataset_fixtures import IDS, report


class RetrievalTests(RetrievalCase):
    async def test_uncached_complete_ranking_has_the_full_eight_seconds(self):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = rank_scores([2.0])
        await self.search()
        self.backend.retrieval = report("氣候", count=2)
        self.backend.retrieval["results"][0]["notes"] += " New description."
        self.backend.rerank = rank_scores([1.0, 2.0])
        self.backend.calls.clear()
        clock, original = [0.0], self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank_capabilities":
                clock[0] += 0.2
            if operation == "rerank":
                clock[0] += min(7.9, timeout)
                if timeout < 7.9:
                    raise BackendTimeout("fake reranker stalled")
            return await original(operation, payload, timeout)

        self.backend.call = call
        with clock_for_request(clock):
            result = await self.search()
        self.assertEqual("applied", result["rerank_status"])
        self.assertEqual([], result["warnings"])
        self.assertEqual([("氣候", 2)], self.rerank_calls())
        self.assertEqual(7900, result["timing_ms"]["rerank"])
        self.assertEqual(
            IDS[:2][::-1], [c["dataset_id"] for c in result["cards"]]
        )

    async def test_order_only_sorter_uses_one_full_call_under_the_deadline(
        self,
    ):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = {"order": [0], "model_revision": MODEL_REVISION}
        await self.search()
        self.backend.retrieval = report("氣候", count=2)
        self.backend.calls.clear()
        clock, original = [0.0], self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                clock[0] += min(4.25, timeout)
                if timeout < 4.25:
                    raise BackendTimeout("fake reranker stalled")
                self.backend.rerank = {
                    "model_revision": MODEL_REVISION,
                    "order": list(reversed(range(len(payload["passages"])))),
                }
            return await original(operation, payload, timeout)

        self.backend.call = call
        with clock_for_request(clock):
            result = await self.search()
        self.assertEqual([("氣候", 2)], self.rerank_calls())
        self.assertEqual(
            [8.0],
            [
                timeout
                for op, _, timeout in self.backend.calls
                if op == "rerank"
            ],
        )
        self.assertEqual("applied", result["rerank_status"])
        self.assertEqual(
            IDS[:2][::-1], [c["dataset_id"] for c in result["cards"]]
        )
        self.assertIsNone(result["relevant_count"])

    async def test_worker_deadlines_shrink_with_remaining_request_budget(self):
        elapsed, original = [0], self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            self.assertLessEqual(timeout, 120 - elapsed[0])
            result = await original(operation, payload, timeout)
            elapsed[0] += 115 if operation == "retrieve" else 1
            return result

        self.backend.call = call
        with clock_for_request(elapsed):
            result = await self.search(conditions=CSV)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.backend.calls[1][2], 5)
        self.assertEqual(self.backend.calls[2][2], 4)
