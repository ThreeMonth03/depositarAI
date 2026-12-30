"""Check candidate limits, ranking batches and the fused order."""

import copy
import dataclasses
from collections.abc import Mapping
from typing import Any
from unittest.mock import patch

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.ranking import ranking_calls
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
)
from depositarai.api.shared.backend import BackendFailure
from depositarai.reranker.contract import REQUEST_DEADLINE_S, rank_scores
from tests.api.retrieval.fixtures.ranking import (
    CSV,
    RetrievalCase,
    clock_for_request,
)
from tests.support.dataset_fixtures import (
    IDS,
    RetrievalFixture,
    report,
    result,
)


class RetrievalTests(RetrievalCase):
    async def test_rerank_uses_normalized_query_and_all_candidates(self):
        query = "ＣＳＶ 氣候"
        self.backend.retrieval = report(query, count=3)
        self.backend.rerank["order"] = [2, 0, 1]
        result = await self.engine.search(
            RetrievalRequest(query=query, top_k=1), "test"
        )
        RetrievalResponse.model_validate(result)
        operation, payload, timeout = self.backend.calls[-1]
        self.assertEqual(operation, "rerank")
        self.assertEqual(payload["query"], "CSV 氣候")
        self.assertEqual(len(payload["passages"]), 3)
        self.assertIn("第 1 個氣候資料集", payload["passages"][0])
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, REQUEST_DEADLINE_S)
        self.assertEqual(result["candidate_count"], 3)
        self.assertEqual(result["cards"][0]["dataset_id"], IDS[2])
        self.assertEqual(len(result["cards"]), 1)

    def fused_pool(self, scores: Mapping[int, float]):
        """Return the requested prefix of 45 rows in fused order.

        :param scores: the reranker score of each row, by its 1-based rank
            in fused order; other rows score -9.
        """
        rows = []
        for index in range(1, 46):
            row = result(1, 1.0 / index)
            row.update(
                dataset_id=f"00000000-0000-4000-8000-{index:012d}",
                name=f"pool-{index}",
                url=f"https://data.depositar.io/dataset/pool-{index}",
                title=f"Fused rank {index}",
            )
            rows.append(row)
        original = type(self.backend).call.__get__(self.backend)

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "retrieve":
                self.backend.calls.append((operation, payload, timeout))
                retrieval = report(
                    payload["query"], conditions=payload["conditions"]
                )
                retrieval["results"] = rows[: payload["top_k"]]
                return copy.deepcopy(retrieval)
            value = await original(operation, payload, timeout)
            if operation != "rerank":
                return value
            return rank_scores(
                [
                    scores.get(int(text.split("\n")[0].split()[-1]), -9.0)
                    for text in payload["passages"]
                ]
            )

        self.backend.call = call
        return [row["dataset_id"] for row in rows]

    async def test_a_hit_past_the_fused_cut_still_reaches_the_reranker(self):
        # Fusion keeps about the best half of each index branch in its
        # first 20, so a dataset only the keyword branch finds, ranked
        # 31st, used to be cut before the reranker could see it.
        self.engine = RetrievalEngine(
            self.backend,
            dataclasses.replace(self.settings, rerank_candidates=20),
        )
        ids = self.fused_pool({31: 4.0})
        self.backend.states = {
            key: "unknown" if index < 5 else "match"
            for index, key in enumerate(ids[:40])
        }
        result = await self.search(top_k=5, conditions=CSV)
        self.assertEqual("ok", result["status"], result["warnings"])
        retrieve, states = self.backend.calls[0], self.backend.calls[1]
        self.assertEqual(40, retrieve[1]["top_k"])
        self.assertEqual(ids[:40], states[1]["ids"])
        self.assertEqual(
            [20, 20],
            [len(c[1]["passages"]) for c in self.backend.calls[2:]],
        )
        # The relevant one first, then confirmed matches before unknowns.
        self.assertEqual(
            [ids[30], *ids[5:9]],
            [card["dataset_id"] for card in result["cards"]],
        )
        self.assertEqual(1, result["relevant_count"])
        # Confirmed matches win the tied band before the pool is counted.
        self.assertEqual(20, result["candidate_count"])
        self.assertEqual(
            {"match": 20, "unknown": 0, "outside": 0, "not_checked": 0},
            result["condition_counts"],
        )
        self.assertEqual([], result["warnings"])

    async def test_the_cpu_ranks_only_one_group_of_twenty(self):
        self.engine = RetrievalEngine(
            self.backend,
            dataclasses.replace(self.settings, rerank_candidates=20),
        )
        ids = self.fused_pool({20: 4.0, 21: 5.0})
        with patch("depositarai.api.retrieval.engine.DEVICE", "cpu"):
            result = await self.search(top_k=5)
        self.assertEqual(20, self.backend.calls[0][1]["top_k"])
        self.assertEqual(ids[19], result["cards"][0]["dataset_id"])
        self.assertEqual("applied", result["rerank_status"])

    async def test_all_calls_of_a_ranking_share_one_deadline(self):
        # 40 rows take two calls; a slow first call leaves the second less
        # time, and none when the deadline has passed.
        for durations, timeouts, status in (
            ((5.0, 1.0), [REQUEST_DEADLINE_S, 3.0], "applied"),
            ((5.0, 3.0), [REQUEST_DEADLINE_S, 3.0], "fallback"),
            ((REQUEST_DEADLINE_S,), [REQUEST_DEADLINE_S], "fallback"),
        ):
            with self.subTest(durations=durations):
                self.backend = RetrievalFixture()
                self.engine = RetrievalEngine(
                    self.backend,
                    dataclasses.replace(self.settings, rerank_candidates=20),
                )
                ids = self.fused_pool({})
                pooled = self.backend.call
                clock, delays = [0.0], iter(durations)

                async def call(
                    operation: str, payload: dict[str, Any], timeout: float
                ):
                    value = await pooled(operation, payload, timeout)
                    if operation == "rerank":
                        clock[0] += next(delays)
                    return value

                self.backend.call = call
                with clock_for_request(clock):
                    result = await self.engine.search(
                        RetrievalRequest(query="氣候", top_k=5), "test"
                    )
                self.assertEqual(
                    timeouts,
                    [c[2] for c in self.backend.calls if c[0] == "rerank"],
                )
                self.assertEqual(status, result["rerank_status"])
                if status == "fallback":
                    self.assertEqual(["rerank_timeout"], result["warnings"])
                    self.assertEqual(
                        ids[:5], [c["dataset_id"] for c in result["cards"]]
                    )

    async def test_without_ranking_the_fused_order_keeps_its_bound(self):
        ids = self.fused_pool({31: 4.0})
        self.backend.rerank = BackendFailure("private")
        result = await self.search(top_k=5)
        self.assertEqual(20, self.backend.calls[0][1]["top_k"])
        self.assertEqual("fallback", result["rerank_status"])
        self.assertEqual(10, result["candidate_count"])
        self.assertEqual(
            ids[:5], [card["dataset_id"] for card in result["cards"]]
        )
        self.assertEqual(10, result["condition_counts"]["not_checked"])
        for settings in (
            dataclasses.replace(self.settings, rerank_enabled=False),
            self.settings,
        ):
            with self.subTest(rerank=settings.rerank_enabled):
                self.backend.calls.clear()
                engine = RetrievalEngine(self.backend, settings)
                search = (
                    engine.search
                    if not settings.rerank_enabled
                    else engine.plain_search
                )
                result = await search(
                    RetrievalRequest(query="氣候", top_k=5), "test"
                )
                self.assertEqual(
                    11 if settings.rerank_enabled else 6,
                    self.backend.calls[0][1]["top_k"],
                )
                self.assertEqual(
                    ["retrieve"], [c[0] for c in self.backend.calls]
                )
                self.assertEqual(
                    ids[:5], [card["dataset_id"] for card in result["cards"]]
                )

    def test_reranker_calls_have_one_text_and_at_most_its_bound(self):
        texts = ["氣候"] * 25 + ["climate"] * 15
        self.assertEqual(
            [
                ("氣候", list(range(20))),
                ("氣候", list(range(20, 25))),
                ("climate", list(range(25, 40))),
            ],
            ranking_calls(texts),
        )
        self.assertEqual(
            [("b", [0, 2]), ("a", [1])], ranking_calls(["b", "a", "b"])
        )
        self.assertEqual([], ranking_calls([]))
