"""Check the reply, and what the site refuses to put into one."""

import copy
from unittest.mock import patch

from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
)
from depositarai.api.shared.backend import BackendFailure
from tests.api.retrieval.fixtures.ranking import CSV, RetrievalCase
from tests.support.dataset_fixtures import (
    IDS,
    condition_parts,
    formats,
    report,
)


class RetrievalTests(RetrievalCase):
    async def test_search_without_a_backend_reports_unavailable(self):
        self.engine = RetrievalEngine(None, self.settings)
        result = await self.search()
        self.assertEqual("unavailable", result["status"])
        self.assertEqual(["retrieval_unavailable"], result["warnings"])

    async def test_recall_keeps_exact_ids_and_reports_a_missing_vector_search(
        self,
    ):
        self.backend.retrieval = {**report("氣候"), "vector_fallback": True}
        response = await self.engine.search(
            RetrievalRequest(query="氣候"),
            "test",
            hints=SearchHints(
                exact_ids=IDS[:1], exclude_version=lambda _: False
            ),
        )
        self.assertEqual(IDS[:1], self.backend.calls[0][1]["exact_ids"])
        self.assertIn("vector_recall_unavailable", response["warnings"])
        self.assertEqual(5, response["candidate_count"])

    async def test_response_omits_retired_answer_and_planning_fields(self):
        for retrieval in (
            None,
            report("氣候", count=0),
            BackendFailure("PRIVATE"),
        ):
            with self.subTest(retrieval=type(retrieval).__name__):
                self.backend.retrieval = retrieval
                result = await self.search()
                self.assertEqual(result["api_version"], "1")
                old = {**result, "api_version": "1-draft"}
                self.assertEqual(
                    RetrievalResponse.model_validate(old).api_version, "1"
                )
                self.assertTrue(
                    {"answer", "planning_status", "clarification"}.isdisjoint(
                        result
                    )
                )

    async def test_server_owned_candidate_count_and_top_k(self):
        result = await self.search(top_k=2)
        self.assertEqual(self.backend.calls[0][1]["top_k"], 20)
        self.assertEqual(self.backend.calls[0][1]["conditions"], {})
        self.assertEqual(result["filter_scope"], "none")
        self.assertEqual(
            [c["dataset_id"] for c in result["cards"]], [IDS[4], IDS[3]]
        )
        self.assertEqual([c["rank"] for c in result["cards"]], [1, 2])
        self.assertEqual(
            result["cards"][0]["url"], report("氣候")["results"][4]["url"]
        )
        payload = self.backend.calls[1][1]
        self.assertEqual(set(payload), {"query", "passages"})
        self.assertNotIn(IDS[0], str(payload))
        self.assertNotIn("https://", str(payload))
        self.backend.calls.clear()
        await self.search(top_k=20)
        self.assertEqual(self.backend.calls[0][1]["top_k"], 40)
        self.backend.calls.clear()
        with patch("depositarai.api.retrieval.engine.DEVICE", "cpu"):
            await self.search(top_k=20)
        self.assertEqual(self.backend.calls[0][1]["top_k"], 20)

    async def test_empty_results_do_not_call_reranker_or_pad_cards(self):
        self.backend.retrieval = report("氣候", count=0)
        result = await self.search()
        self.assertEqual(result["cards"], [])
        self.assertEqual(result["rerank_status"], "not_run")
        self.assertEqual([c[0] for c in self.backend.calls], ["retrieve"])

    async def test_retrieval_identity_or_url_drift_discards_results(self):
        original = report("氣候")
        for field, value in (
            ("query_sha256", "c" * 64),
            ("manifest_sha256", "c" * 64),
            ("conditions", {"formats": formats(["CSV"])}),
            ("url", "https://evil.invalid"),
        ):
            self.backend.retrieval = copy.deepcopy(original)
            if field == "url":
                self.backend.retrieval["results"][0][field] = value
            else:
                self.backend.retrieval[field] = value
            result = await self.search()
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["cards"], [])
            self.assertIn("retrieval_unavailable", result["warnings"])

    async def test_condition_identity_and_labels_are_exact(self):
        original = copy.deepcopy(self.backend.states)
        for states in (
            {IDS[0]: "match"},
            {**original, "unknown-id": "match"},
            {**original, IDS[0]: True},
        ):
            self.backend.states = states
            result = await self.search(conditions=CSV)
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["cards"], [])
        self.backend.states = original
        good = condition_parts(original, {"formats": None})
        for parts in (
            {**good, IDS[0]: {"formats": "match"}},
            {**good, IDS[0]: {}},
            {**good, IDS[0]: {"formats": "unknown", "time": "match"}},
            {k: v for k, v in good.items() if k != IDS[0]},
        ):
            self.backend.parts = parts
            result = await self.search(conditions=CSV)
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["cards"], [])
        self.backend.parts = None
        self.backend.state_digest = "c" * 64
        result = await self.search(conditions=CSV)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["cards"], [])
