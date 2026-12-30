"""Check the original order and warnings when ranking fails or is disabled."""

import dataclasses
import json

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.reranker.contract import MODEL_REVISION
from tests.api.retrieval.fixtures.ranking import RetrievalCase
from tests.support.dataset_fixtures import IDS, report


class RetrievalTests(RetrievalCase):
    async def test_a_ranking_programming_error_is_not_a_model_outage(self):
        self.backend.rerank = RuntimeError("broken adapter")
        with self.assertRaises(RuntimeError):
            await self.search()

    async def test_disabled_reranking_uses_requested_bound_and_no_llm(self):
        self.engine = RetrievalEngine(
            self.backend,
            dataclasses.replace(self.settings, rerank_enabled=False),
        )
        for found, more in ((1, False), (2, True)):
            with self.subTest(found=found):
                self.backend.calls.clear()
                self.backend.retrieval = report("氣候", count=found)
                result = await self.search(top_k=1)
                (call,) = self.backend.calls
                self.assertEqual("retrieve", call[0])
                # One more than the page shows tells whether there are more.
                self.assertEqual(2, call[1]["top_k"])
                self.assertEqual("disabled", result["rerank_status"])
                (card,) = result["cards"]
                self.assertEqual("not_checked", card["condition_status"])
                self.assertEqual(1, result["candidate_count"])
                self.assertIs(more, result["more_relevant"])

    async def test_rerank_failure_preserves_exact_original_cards(self):
        self.backend.rerank = BackendTimeout("PRIVATE")
        original = (await self.search())["cards"]
        for value, warning in (
            (BackendTimeout("PRIVATE"), "rerank_timeout"),
            (BackendFailure("PRIVATE"), "rerank_unavailable"),
            (None, "rerank_unavailable"),
            ({"error": "unavailable", "order": []}, "rerank_unavailable"),
            (
                {"order": [0, 1], "model_revision": MODEL_REVISION},
                "rerank_unavailable",
            ),
            (
                {"order": [0, 1, 2, 3, 4], "model_revision": "wrong"},
                "rerank_unavailable",
            ),
            (
                {
                    "order": [0, 1, 2, 3, 4],
                    "model_revision": MODEL_REVISION,
                    "url": "https://evil.invalid",
                },
                "rerank_unavailable",
            ),
        ):
            self.backend.rerank = value
            with self.assertLogs("depositarai.api.retrieval") as logs:
                result = await self.search()
            (line,) = (json.loads(row.getMessage()) for row in logs.records)
            self.assertEqual(
                ("retrieval_degraded", "rerank", "test"),
                (line["event"], line["stage"], line["request_id"]),
            )
            self.assertEqual(
                warning == "rerank_timeout", line["kind"] == "BackendTimeout"
            )
            self.assertNotIn("PRIVATE", str(line))
            self.assertEqual(result["cards"], original)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["ranking"], "opensearch-haystack-rrf")
            self.assertEqual(result["rerank_status"], "fallback")
            self.assertEqual(result["warnings"], [warning])
            self.assertNotIn("PRIVATE", str(result))

    async def test_a_broken_ranking_after_embedding_failure_keeps_keyword_hits(
        self,
    ):
        self.backend.retrieval = {**report("氣候"), "vector_fallback": True}
        for reply in (["broken"], {"error": "busy", "order": []}):
            self.backend.rerank = reply
            result = await self.search()
            self.assertEqual("ok", result["status"])
            self.assertEqual("fallback", result["rerank_status"])
            self.assertEqual(
                ["vector_recall_unavailable", "rerank_unavailable"],
                result["warnings"],
            )
            self.assertEqual(
                IDS[:5], [card["dataset_id"] for card in result["cards"]]
            )
