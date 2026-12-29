"""Check score reuse and isolation across refinements and sessions."""

import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import (
    SESSION_EXPIRY_HEADER,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.backend import BackendTimeout
from depositarai.api.shared.config import Settings
from depositarai.api.shared.rerank_replay import passage
from depositarai.api.shared.session_cache import SIZES
from depositarai.reranker.contract import PROMPT_SHA256, rank_scores
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    ConversationHTTPFixture,
    formats,
    in_memory,
    ranked_with_digests,
    report,
)


class ConversationRankingLatencyTests(unittest.IsolatedAsyncioTestCase):
    async def simulate_turns(
        self, cache_size: int, followup_prompt: str = PROMPT_SHA256
    ):
        clock = [0.0]
        fake_time = SimpleNamespace(monotonic=lambda: clock[0])
        delays = {
            "scope": 1.3,
            "conversation_second_opinion": 0,
            "conversation_plan": 3.9,
            "conversation_translate": 2.9,
            "retrieve": 1.5,
            "condition_states": 0.005,
        }
        backend = ConversationFixture()
        prompt_digest = PROMPT_SHA256
        backend.english = {"topic_en": ["climate", "climatology"]}
        rows = report("氣候", count=7)["results"]
        scores = {}
        for i, (row, score) in enumerate(
            zip(rows, [1, 1, -13, -2, 3, -14, 2], strict=True)
        ):
            text = "氣候"
            if i % 2 == 0:
                row.update(
                    title=f"Climate data {i}",
                    tags=["climate"],
                    notes="Monthly climate observations.",
                )
                text = "climate"
            scores[text, passage(row)] = score
        original = backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "rerank":
                clock[0] += 0.8 * len(payload["passages"])
                return ranked_with_digests(
                    [scores[payload["query"], p] for p in payload["passages"]],
                    prompt_digest,
                )
            clock[0] += delays[operation]
            return value

        backend.call = call
        settings = Settings(
            "a" * 40, "b" * 64, Path("sha256-" + "1" * 64), Path("key"), True
        )
        engine = ConversationEngine(settings, backend)
        expiry = int(time.time() * 1000) + 60_000
        backend.retrieval = report("氣候")
        backend.retrieval["results"] = deepcopy(rows[:6])
        with (
            patch("asyncio.to_thread", in_memory),
            patch("depositarai.api.conversation.engine.time", fake_time),
            patch("depositarai.api.conversation.planning.time", fake_time),
            patch("depositarai.api.conversation.context.time", fake_time),
            patch("depositarai.api.retrieval.search_run.time", fake_time),
            patch("depositarai.api.retrieval.rerank.time", fake_time),
            patch.dict(SIZES, score=cache_size),
        ):
            first = await engine.turn(
                TurnRequest(query="找氣候資料", top_k=6),
                "first",
                session=ScoreCacheSessionKey("d" * 64, expiry),
            )
            self.assertEqual(
                60,
                next(
                    t
                    for op, _, t in backend.calls
                    if op == "conversation_plan"
                ),
            )
            backend.calls.clear()
            prompt_digest = followup_prompt
            backend.plan.update(
                kind="refine", topic=None, roles={"CSV": "include"}
            )
            backend.retrieval = report(
                "氣候", conditions={"formats": formats(["CSV"])}
            )
            backend.retrieval["results"] = deepcopy(
                [rows[i] for i in (2, 1, 0, 6, 4, 5)]
            )
            for i, row in enumerate(backend.retrieval["results"], 1):
                row["rank_fusion_score"] = 1.0 / i
            refined = await engine.turn(
                TurnRequest(
                    query="只要 CSV",
                    state=first.state,
                    top_k=6,
                ),
                "refined",
                session=ScoreCacheSessionKey("d" * 64, expiry),
                capture_replay=True,
            )
        return first, refined, backend.calls

    async def test_refinement_scores_only_new_passages_with_same_results(self):
        cold, before, old_calls = await self.simulate_turns(0)
        warmup, after, new_calls = await self.simulate_turns(2048)

        def evidence(turn: TurnResponse):
            return turn.model_dump(
                exclude={"timing_ms": True, "search": {"timing_ms"}}
            )

        self.assertEqual(evidence(cold), evidence(warmup))
        self.assertEqual(evidence(before), evidence(after))
        self.assertIsNone(warmup.search._rerank_replay)
        self.assertEqual(6, len(after.search._rerank_replay["inputs"]))
        cold_replay = before.search._rerank_replay
        warm_replay = after.search._rerank_replay
        self.assertEqual([[0, 1, 2, 3], [4, 5]], cold_replay["calls"])
        self.assertEqual([[2]], warm_replay["calls"])
        self.assertEqual([], cold_replay["cache_hits"])
        self.assertEqual(
            cold_replay | {"calls": [[2]], "cache_hits": [0, 1, 3, 4, 5]},
            warm_replay,
        )
        self.assertEqual("ok", after.status)
        self.assertEqual(6, after.search.candidate_count)
        self.assertEqual(4, after.search.relevant_count)
        # Condition evidence cannot move a weaker card across a score gap.
        self.assertEqual(
            [IDS[i] for i in (4, 6, 1, 0, 2, 5)],
            [card.dataset_id for card in after.search.cards],
        )
        for calls in (old_calls, new_calls):
            candidates = next(
                p for op, p, _ in calls if op == "condition_states"
            )
            self.assertEqual(
                [IDS[i] for i in (2, 1, 0, 6, 4, 5)], candidates["ids"]
            )
        self.assertEqual(14400, cold.timing_ms["total"])
        self.assertEqual(14400, warmup.timing_ms["total"])
        self.assertEqual(11505, before.timing_ms["total"])
        self.assertEqual(4800, before.timing_ms["search_rerank"])
        self.assertEqual(7505, after.timing_ms["total"])
        self.assertEqual(800, after.timing_ms["search_rerank"])
        self.assertEqual(
            [("climate", 1)],
            [
                (p["query"], len(p["passages"]))
                for op, p, _ in new_calls
                if op == "rerank"
            ],
        )

    async def test_changed_prompt_keeps_retrieval_order_on_refinement(self):
        _, refined, _ = await self.simulate_turns(2048, "e" * 64)
        self.assertEqual("fallback", refined.search.rerank_status)
        self.assertEqual(
            ["unknown_condition_results_retained", "rerank_unavailable"],
            refined.search.warnings,
        )
        # The first retrieved row has unknown CSV status, so it follows
        # the confirmed matches in their original order.
        self.assertEqual(
            [IDS[i] for i in (1, 0, 6, 4, 5, 2)],
            [card.dataset_id for card in refined.search.cards],
        )
        self.assertIsNone(refined.search.rerank_scores)
        self.assertIsNone(refined.search.relevant_count)
        self.assertIsNone(refined.search._rerank_replay)


class ConversationRetrievalTests(unittest.TestCase):
    def test_a_warm_session_cannot_change_another_sessions_timeout(self):
        backend = ConversationFixture()
        fixture = ConversationHTTPFixture(self, backend)
        original = backend.call
        timeout = False

        async def call(
            operation: str, payload: dict[str, Any], seconds: float
        ):
            if operation == "rerank":
                if timeout:
                    raise BackendTimeout("fake reranker stalled")
                return rank_scores(list(range(len(payload["passages"]))))
            return await original(operation, payload, seconds)

        backend.call = call
        fixture.headers["X-Depositar-Client"] = "a" * 64
        fixture.headers["X-Depositar-Session"] = "b" * 64
        fixture.headers[SESSION_EXPIRY_HEADER] = str(
            int(time.time() * 1000) + 60_000
        )
        warm = fixture.turn().json()["search"]
        self.assertEqual("applied", warm["rerank_status"])
        timeout = True
        fixture.headers["X-Depositar-Session"] = "c" * 64
        cold = fixture.turn().json()["search"]
        del fixture.headers["X-Depositar-Session"]
        del fixture.headers[SESSION_EXPIRY_HEADER]
        direct = fixture.turn().json()["search"]
        for value in (cold, direct):
            self.assertEqual("fallback", value["rerank_status"])
            self.assertIn("rerank_timeout", value["warnings"])
            self.assertIsNone(value["relevant_count"])
            self.assertEqual(
                IDS[:5], [c["dataset_id"] for c in value["cards"]]
            )
