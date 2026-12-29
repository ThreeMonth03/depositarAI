"""Check condition verification and ranking across the index boundary."""

import unittest
from typing import Any

from depositarai.api.retrieval.relevance import CALIBRATED_RELEVANCE_FLOOR
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.backend import BackendFailure
from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import (
    CONDITIONS,
    ConversationFixture,
    ConversationHTTPFixture,
    report,
)


class ConversationRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.backend.plan["roles"] = {"2025 年": "include"}
        self.fixture = ConversationHTTPFixture(
            self, self.backend, query="找 2025 年的氣候資料"
        )

    def test_scope_planner_prefilter_and_rerank_without_selection(self):
        response = self.fixture.turn(top_k=3)
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()["search"]
        self.assertEqual(value["filter_scope"], "index_prefilter")
        self.assertEqual(value["condition_counts"]["outside"], 0)
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
                "condition_states",
                "rerank",
            ],
        )
        self.assertEqual(self.backend.calls[3][1]["conditions"], CONDITIONS)
        self.assertTrue(
            {"answer", "planning_status", "clarification"}.isdisjoint(value)
        )
        self.assertEqual(
            value["warnings"], ["unknown_condition_results_retained"]
        )

    def test_retrieval_failure_never_falls_back_to_another_backend(self):
        self.backend.retrieval = BackendFailure("PRIVATE")
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("PRIVATE", response.text)
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
            ],
        )
        self.assertIsNone(response.json()["search"])
        self.assertEqual(response.json()["state"]["topic"], "")

    def test_index_state_disagreement_does_not_commit_new_state(self):
        original = self.backend.call

        async def disagree(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "condition_states":
                value["states"][next(iter(value["states"]))] = "outside"
            return value

        self.backend.call = disagree
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 503)
        self.assertIsNone(response.json()["search"])
        self.assertEqual(response.json()["state"]["topic"], "")

    def test_missing_conditions_use_the_same_retriever_with_empty_conditions(
        self,
    ):
        self.backend.plan["roles"] = {}
        response = self.fixture.turn(query="找氣候資料")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["search"]["filter_scope"], "none")
        self.assertEqual(self.backend.calls[3][1]["conditions"], {})
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
                "rerank",
            ],
        )

    def test_unknowns_are_visible_and_not_reported_as_confirmed_matches(self):
        original = self.backend.call

        async def unknown(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "condition_states":
                value["states"] = dict.fromkeys(value["states"], "unknown")
                value["parts"] = {
                    key: dict.fromkeys(parts, "unknown")
                    for key, parts in value["parts"].items()
                }
            return value

        self.backend.call = unknown
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()["search"]
        self.assertTrue(
            all(c["condition_status"] == "unknown" for c in value["cards"])
        )
        self.assertEqual(value["condition_counts"]["match"], 0)
        self.assertIn("unknown_condition_results_retained", value["warnings"])

    def test_confirmed_matches_rank_before_unconfirmed_results(self):
        original = self.backend.call
        unknown = set()

        async def mixed(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "condition_states":
                for position, key in enumerate(value["states"]):
                    if position % 2 == 0:
                        unknown.add(key)
                        value["states"][key] = "unknown"
                        value["parts"][key] = dict.fromkeys(
                            value["parts"][key], "unknown"
                        )
            return value

        self.backend.call = mixed
        response = self.fixture.turn(top_k=3)
        self.assertEqual(response.status_code, 200, response.text)
        cards = response.json()["search"]["cards"]
        statuses = [card["condition_status"] for card in cards]
        self.assertEqual("match", statuses[0])
        self.assertIn("unknown", statuses)
        self.assertEqual(
            statuses, sorted(statuses, key=lambda status: status == "unknown")
        )
        ids = [card["dataset_id"] for card in cards]
        self.assertEqual(
            {i for i in ids if i in unknown},
            {ids[i] for i, s in enumerate(statuses) if s == "unknown"},
        )
        self.assertEqual([1, 2, 3], [card["rank"] for card in cards])

    def _score_and_mark_unknown(self, unknown, order):
        original = self.backend.call

        async def scored(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                # Every third passage falls below the relevance floor.
                return rank_scores(
                    [
                        CALIBRATED_RELEVANCE_FLOOR - 1 - i
                        if i % 3 == 2
                        else 5.0 - i
                        for i in range(len(payload["passages"]))
                    ]
                )
            value = await original(operation, payload, timeout)
            if operation == "condition_states":
                order.extend(payload["ids"])
                for position, key in enumerate(value["states"]):
                    if position % 2 == 0:
                        unknown.add(key)
                        value["states"][key] = "unknown"
                        value["parts"][key] = dict.fromkeys(
                            value["parts"][key], "unknown"
                        )
            return value

        self.backend.call = scored

    def test_relevant_results_precede_weaker_ones_then_confirmed_matches(
        self,
    ):
        unknown, order = set(), []
        self._score_and_mark_unknown(unknown, order)
        response = self.fixture.turn(top_k=5)
        self.assertEqual(response.status_code, 200, response.text)
        search = response.json()["search"]
        relevant = {key for i, key in enumerate(order) if i % 3 != 2}
        ids = [card["dataset_id"] for card in search["cards"]]
        count = search["relevant_count"]
        self.assertEqual(sum(i in relevant for i in ids), count)
        self.assertTrue(0 < count < len(ids))
        self.assertTrue(all(i in relevant for i in ids[:count]))
        self.assertFalse(any(i in relevant for i in ids[count:]))
        # These scores are more than a tie band apart, so the strongest
        # card stays first even though its condition is unverified.
        self.assertIn(ids[0], unknown)
        self.assertEqual(ids[0], order[0])
        self.assertEqual("applied", search["rerank_status"])
        # Each card keeps the score the reranker gave its passage.
        expected = {
            key: CALIBRATED_RELEVANCE_FLOOR - 1 - i if i % 3 == 2 else 5.0 - i
            for i, key in enumerate(order)
        }
        self.assertEqual([expected[i] for i in ids], search["rerank_scores"])
        valid = RetrievalResponse.model_validate(search).model_dump()
        for change in (
            {"rerank_scores": search["rerank_scores"][:-1]},
            {"relevant_count": 0},
            {"rerank_scores": [float("nan")] * len(ids)},
            {"rerank_scores": [float("inf")] * len(ids)},
        ):
            with self.subTest(change=sorted(change)):
                with self.assertRaises(ValueError):
                    RetrievalResponse.model_validate({**valid, **change})

    def test_unscored_or_failed_reranking_reports_no_relevance(self):
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["search"]["relevant_count"])
        self.assertIsNone(response.json()["search"]["rerank_scores"])
        self.assertEqual("applied", response.json()["search"]["rerank_status"])
        self.backend.fail = "rerank"
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 200, response.text)
        search = response.json()["search"]
        self.assertIsNone(search["relevant_count"])
        self.assertIsNone(search["rerank_scores"])
        self.assertEqual("fallback", search["rerank_status"])
        valid = dict(search, rerank_status="applied", relevant_count=0)
        RetrievalResponse.model_validate(valid)
        for change in (
            {"relevant_count": 1, "rerank_status": "fallback"},
            {"relevant_count": len(search["cards"]) + 1},
            {"relevant_count": -1},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                RetrievalResponse.model_validate({**valid, **change})

    def test_clearing_the_last_condition_keeps_the_same_retrieval_operation(
        self,
    ):
        first = self.fixture.turn()
        self.assertEqual(first.status_code, 200, first.text)
        self.backend.plan.update(
            kind="refine", topic=None, roles={"不限年份": "remove"}
        )
        second = self.fixture.turn(
            query="不限年份", state=first.json()["state"]
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["search"]["filter_scope"], "none")
        requests = [
            payload
            for operation, payload, _ in self.backend.calls
            if operation == "retrieve"
        ]
        self.assertEqual(
            [payload["conditions"] for payload in requests], [CONDITIONS, {}]
        )
        self.assertTrue(
            all(payload["query"] == "氣候" for payload in requests)
        )

    def test_index_manifest_mismatch_stops_before_ranker(self):
        self.backend.retrieval = report("氣候", conditions=CONDITIONS)
        self.backend.retrieval["manifest_sha256"] = "c" * 64
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 503)
        self.assertIsNone(response.json()["search"])
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
            ],
        )
