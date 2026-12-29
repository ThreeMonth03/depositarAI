"""Check cold ranking budgets, batching and timeouts."""

import threading
import time
import unittest
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.retrieval.search_run import SearchRun
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.api.shared.backend import BackendTimeout
from depositarai.api.shared.config import Settings
from depositarai.api.shared.rerank_replay import passage
from depositarai.reranker import model
from depositarai.reranker.contract import (
    INFERENCE_BUDGET_S,
    MAX_CANDIDATES,
    REQUEST_DEADLINE_S,
    prompt,
)
from depositarai.reranker.server import Server
from tests.support.dataset_fixtures import (
    ConversationFixture,
    ConversationHTTPFixture,
    report,
)


class TimedRankingBackend(ConversationFixture):
    """Run the production rank loop with fixed CPU-only inference costs."""

    def __init__(self, *, stall: bool):
        super().__init__()
        self.clock = 0.0
        self.retrieval_seconds = 1.7
        self.stall = stall
        self.english = {"topic_en": ["climate", "climatology"]}
        self.retrieval = report("氣候", count=1)
        template = self.retrieval["results"][0]
        rows, self.scores = [], {}
        for i in range(2 * MAX_CANDIDATES):
            row = deepcopy(template)
            row.update(
                dataset_id=f"00000000-0000-0000-0000-{i + 1:012d}",
                name=f"climate-{i}",
                url=f"https://data.depositar.io/dataset/climate-{i}",
                rank_fusion_score=1.0 / (i + 1),
            )
            query = "climate" if i % 8 >= 5 else "氣候"
            row["title"] = (
                f"Climate series {i}"
                if query == "climate"
                else f"第 {i} 組氣候觀測"
            )
            row["tags"] = []
            words = 530 if i % 5 == 0 else 1 + i % 7
            row["notes"] = " ".join([query] * words)
            tokens = tuple(prompt(query, passage(row)).split())
            self.scores[tokens[:512]] = i // 2 - 15
            rows.append(row)
        self.retrieval["results"] = rows
        self.batches = []
        self.ranker = model.Ranker.__new__(model.Ranker)
        self.ranker._batch_times = {}
        self.ranker._request_rejected_since = None
        self.ranker.torch = SimpleNamespace(
            inference_mode=nullcontext,
            cuda=SimpleNamespace(OutOfMemoryError=MemoryError),
        )
        self.ranker.tokenizer = Mock(side_effect=self.tokenize)
        self.ranker.tokenizer.pad.side_effect = self.pad
        self.ranker.model = Mock(side_effect=self.forward)

    def monotonic(self):
        return self.clock

    @staticmethod
    def tokenize(
        prompts: Sequence[str],
        *,
        padding: bool = False,
        truncation: bool = False,
        max_length: int | None = None,
    ):
        if padding:
            raise ValueError("expected unpadded prompts")
        limit = max_length if truncation else None
        return {"input_ids": [text.split()[:limit] for text in prompts]}

    @staticmethod
    def pad(
        encoded: dict[str, list[list[str | None]]],
        *,
        padding: bool,
        padding_side: str,
        return_tensors: str,
    ):
        rows = [row.copy() for row in encoded["input_ids"]]
        width = max(map(len, rows))
        if padding:
            for row in rows:
                pads = [None] * (width - len(row))
                if padding_side == "left":
                    row[:0] = pads
                else:
                    row.extend(pads)
        if return_tensors != "pt" or any(len(row) != width for row in rows):
            raise ValueError("expected a rectangular tensor")
        masks = [[token is not None for token in row] for row in rows]
        return {
            "input_ids": Mock(to=Mock(return_value=rows)),
            "attention_mask": Mock(to=Mock(return_value=masks)),
        }

    def score(self, row: list[str | None], mask: list[bool]):
        # Mask the fake pads, but let a position shift or excess context
        # change the score, as they can for a real model.
        active = tuple(
            token for token, attend in zip(row, mask, strict=True) if attend
        )
        return self.scores[active[:512]] + mask.index(True) + len(active[512:])

    def forward(
        self,
        input_ids: list[list[str | None]],
        attention_mask: list[list[bool]],
        *,
        use_cache: bool,
    ):
        if use_cache:
            raise AssertionError("ranking must score independent pairs")
        self.batches.append(tuple(input_ids))
        self.clock += 0.105 + 0.020 * len(input_ids)
        logits = Mock()
        logits.view.return_value.cpu.return_value.tolist.return_value = [
            self.score(row, mask)
            for row, mask in zip(input_ids, attention_mask, strict=True)
        ]
        return SimpleNamespace(logits=logits)

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        value = await super().call(operation, payload, timeout)
        if operation != "rerank":
            self.clock += {
                "scope": 1.4,
                "conversation_second_opinion": 0,
                "conversation_plan": 3.8,
                "conversation_translate": 3.0,
                "retrieve": self.retrieval_seconds,
            }[operation]
            return value
        if self.stall and payload["query"] == "climate":
            self.clock += timeout
            raise BackendTimeout("second group exceeded remaining budget")
        return self.ranker.rank(payload["query"], payload["passages"])


class ConversationColdRerankTests(unittest.IsolatedAsyncioTestCase):
    async def first_turn(
        self,
        *,
        serial: bool,
        stall: bool = False,
        planner_budget: float = 60,
        retrieval_seconds: float = 1.7,
    ):
        backend = TimedRankingBackend(stall=stall)
        backend.retrieval_seconds = retrieval_seconds
        if serial:
            # The serial baseline uses the observed CPU fixture cost per pair.
            backend.ranker._batch_times[1] = deque(
                [(backend.monotonic(), 0.125)],
                maxlen=model.BATCH_TIMING_WINDOW,
            )
        settings = Settings(
            "a" * 40, "b" * 64, Path("catalog"), Path("key"), True
        )
        engine = ConversationEngine(settings, backend)
        rank_candidates = engine.search.reranker.rerank_candidates
        candidates = []

        async def capture(
            run: SearchRun,
            found: ValidatedSearch,
            session: ScoreCacheSessionKey | None,
            message_words: str,
        ):
            ranked = await rank_candidates(run, found, session, message_words)
            scores = run.result.get("_scores")
            if scores is not None:
                candidates.extend(
                    (row["dataset_id"], scores[row["dataset_id"]])
                    for row in ranked.rows
                )
            return ranked

        batch_mode = (
            patch.object(model, "INFERENCE_BATCH_SIZE", 1, create=True)
            if serial
            else nullcontext()
        )
        with (
            batch_mode,
            patch("depositarai.api.conversation.engine.time", backend),
            patch("depositarai.api.conversation.planning.time", backend),
            patch("depositarai.api.conversation.context.time", backend),
            patch("depositarai.api.retrieval.search_run.time", backend),
            patch("depositarai.api.retrieval.rerank.time", backend),
            patch.object(engine.search.reranker, "rerank_candidates", capture),
            patch.object(model, "time", backend),
        ):
            turn = await engine.turn(
                TurnRequest(query="找氣候資料", top_k=20), "cold"
            )
        self.assertAlmostEqual(
            planner_budget,
            next(t for op, _, t in backend.calls if op == "conversation_plan"),
        )
        return turn, backend, candidates

    @staticmethod
    def evidence(turn: TurnResponse):
        return turn.model_dump(
            exclude={"timing_ms": True, "search": {"timing_ms"}}
        )

    async def test_reranking_uses_the_remaining_turn_budget(self):
        # Leave room for translation, then spend the spare time in recall.
        with patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 34):
            turn, backend, _ = await self.first_turn(
                serial=False, planner_budget=22.6, retrieval_seconds=23.7
            )
        self.assertEqual(turn.search.rerank_status, "applied")
        self.assertAlmostEqual(turn.timing_ms["total"], 33855, places=1)
        timeouts = [t for op, _, t in backend.calls if op == "rerank"]
        self.assertAlmostEqual(timeouts[0], 2.1)
        self.assertGreater(timeouts[0], timeouts[1])
        self.assertGreater(timeouts[1], timeouts[2])

    async def test_batching_shortens_a_cold_turn_and_keeps_the_full_ranking(
        self,
    ):
        before, _, serial_candidates = await self.first_turn(serial=True)
        after, batched, batched_candidates = await self.first_turn(
            serial=False
        )

        self.assertEqual(self.evidence(before), self.evidence(after))
        expected = [
            (row["dataset_id"], i // 2 - 15)
            for i, row in enumerate(batched.retrieval["results"])
        ]
        self.assertEqual(40, len(batched_candidates))
        self.assertEqual(
            sorted(expected, key=lambda row: -row[1]), batched_candidates
        )
        self.assertEqual(serial_candidates, batched_candidates)
        self.assertEqual("ok", after.status)
        self.assertEqual("applied", after.search.rerank_status)
        self.assertEqual(20, after.search.candidate_count)
        self.assertEqual(18, after.search.relevant_count)
        self.assertAlmostEqual(14900, before.timing_ms["total"], places=1)
        self.assertAlmostEqual(11855, after.timing_ms["total"], places=1)
        self.assertGreaterEqual(
            before.timing_ms["total"] - after.timing_ms["total"], 2000
        )
        self.assertEqual(
            [4, 4, 4, 4, 4, 4, 1, 4, 4, 4, 3],
            [len(batch) for batch in batched.batches],
        )
        self.assertEqual(
            ["climate", "climatology"],
            next(
                p["alternates"]
                for op, p, _ in batched.calls
                if op == "retrieve"
            ),
        )

    async def test_late_group_still_discards_all_ranking_scores(self):
        before, serial, _ = await self.first_turn(serial=True, stall=True)
        after, batched, _ = await self.first_turn(serial=False, stall=True)

        self.assertEqual(self.evidence(before), self.evidence(after))
        self.assertEqual("fallback", after.search.rerank_status)
        self.assertEqual(["rerank_timeout"], after.search.warnings)
        self.assertAlmostEqual(17900, after.timing_ms["total"], places=1)
        for backend in (serial, batched):
            calls = [(p, t) for op, p, t in backend.calls if op == "rerank"]
            self.assertEqual(
                ["氣候", "氣候", "climate"], [p["query"] for p, _ in calls]
            )
            self.assertEqual(REQUEST_DEADLINE_S, calls[0][1])
            self.assertLess(calls[1][1], REQUEST_DEADLINE_S)
            self.assertLess(calls[2][1], calls[1][1])


class ConversationRetrievalTests(unittest.TestCase):
    def test_model_budget_http_failure_discards_earlier_group_scores(self):
        backend = TimedRankingBackend(stall=False)
        local = RetrievalBackend()
        fixture = ConversationHTTPFixture(self, backend)
        fixture_call = backend.call
        requests, expired = [], []

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                return await local.call(operation, payload, timeout)
            return await fixture_call(operation, payload, timeout)

        def forward(
            input_ids: list[list[str | None]],
            attention_mask: list[list[bool]],
            *,
            use_cache: bool,
        ):
            logits = backend.forward(
                input_ids, attention_mask, use_cache=use_cache
            )
            if input_ids[0][0] == "question:climate":
                backend.clock += INFERENCE_BUDGET_S
            return logits

        def rank(
            query: str,
            passages: Sequence[str],
            *,
            deadline: float,
            batch_slot: Callable[[float], AbstractContextManager[Any]],
        ):
            requests.append(query)
            offset = backend.clock - time.monotonic()
            try:
                return backend.ranker.rank(
                    query,
                    passages,
                    deadline=deadline + offset,
                    batch_slot=lambda expires: batch_slot(expires - offset),
                )
            except TimeoutError:
                expired.append(query)
                raise

        backend.call = call
        backend.ranker.model.side_effect = forward
        server = Server(("127.0.0.1", 0), SimpleNamespace(rank=rank))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with (
            patch.object(model, "time", backend),
            patch.object(
                Settings, "from_environment", return_value=fixture.settings
            ),
            patch(
                "depositarai.api.backend_operations.service_address",
                return_value="http://%s:%d" % server.server_address,
            ),
        ):
            response = fixture.turn(top_k=20)

        self.assertEqual(["氣候", "氣候", "climate"], requests)
        self.assertEqual(["climate"], expired)
        self.assertEqual(200, response.status_code)
        search = response.json()["search"]
        self.assertEqual("fallback", search["rerank_status"])
        self.assertEqual(["rerank_timeout"], search["warnings"])
        self.assertIsNone(search["rerank_scores"])
        self.assertIsNone(search["relevant_count"])
        self.assertEqual(
            [row["dataset_id"] for row in backend.retrieval["results"][:20]],
            [card["dataset_id"] for card in search["cards"]],
        )
