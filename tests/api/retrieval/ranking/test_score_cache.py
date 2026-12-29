"""Check cache identity, invalidation and expiry across sessions."""

import asyncio
import dataclasses
from unittest.mock import patch

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.api.shared.backend import BackendTimeout
from depositarai.api.shared.session_cache import SIZES
from depositarai.reranker.contract import (
    MODEL_REVISION,
    REQUEST_DEADLINE_S,
    rank_scores,
)
from tests.api.retrieval.fixtures.ranking import (
    SESSION,
    RetrievalCase,
    clock_for_request,
)
from tests.support.dataset_fixtures import IDS, ranked_with_digests, report


class RetrievalTests(RetrievalCase):
    async def test_cached_rank_depends_on_exact_input_and_identity(self):
        self.backend.rerank = rank_scores([2.0])

        async def ranked(query: str = "氣候"):
            self.backend.calls.clear()
            result = await self.engine.search(
                RetrievalRequest(query=query), "test", SESSION
            )
            self.assertEqual("applied", result["rerank_status"])
            self.assertEqual(1, result["relevant_count"])
            return self.rerank_calls()

        self.backend.retrieval = report("氣候", count=1)
        self.assertEqual([("氣候", 1)], await ranked())
        self.assertEqual([], await ranked())
        self.backend.retrieval = report("海洋", count=1)
        self.assertEqual([("海洋", 1)], await ranked("海洋"))

        self.backend.retrieval = report("氣候", count=1)
        self.backend.retrieval["results"][0]["notes"] += " 新說明。"
        self.assertEqual([("氣候", 1)], await ranked())
        for name in ("MODEL_ID", "MODEL_REVISION"):
            with patch(f"depositarai.api.retrieval.rerank.{name}", "other"):
                self.assertEqual([("氣候", 1)], await ranked())

        self.engine.settings = dataclasses.replace(
            self.settings, manifest_sha256="c" * 64
        )
        self.backend.retrieval["manifest_sha256"] = "c" * 64
        self.assertEqual([("氣候", 1)], await ranked())
        self.assertEqual([], await ranked())

    async def test_changed_model_falls_back_once_for_this_session(self):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = ranked_with_digests([1])
        await self.search()

        self.backend.retrieval = report("氣候", count=2)
        self.backend.rerank = ranked_with_digests([3])
        self.backend.rerank["_reranker_digests"][0] = "e" * 64
        result = await self.search()
        self.assertEqual("fallback", result["rerank_status"])
        self.assertEqual(["rerank_unavailable"], result["warnings"])
        self.assertEqual(IDS[:2], [c["dataset_id"] for c in result["cards"]])
        self.assertIsNone(result["rerank_scores"])
        self.assertFalse(self.engine.session_cache.kinds["score"])
        self.backend.rerank = ranked_with_digests([1, 3])
        self.backend.rerank["_reranker_digests"][0] = "e" * 64
        for _ in range(4):
            result = await self.search()
            self.assertEqual("applied", result["rerank_status"])
            self.assertEqual(IDS[1], result["cards"][0]["dataset_id"])
        self.assertEqual(
            [("氣候", 1), ("氣候", 1), ("氣候", 2)], self.rerank_calls()
        )

    async def test_equal_cached_scores_keep_the_current_passage_order(self):
        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        self.backend.rerank = rank_scores([1, 1])
        texts = ["water", "water"]
        await rank(
            texts, ["river", "lake"], self.backend.call, float("inf"), scope
        )
        order, _ = await rank(
            texts, ["lake", "river"], self.backend.call, float("inf"), scope
        )
        self.assertEqual(
            ([0, 1], [("water", 2)]), (order, self.rerank_calls())
        )

    async def test_disagreement_only_clears_the_sessions_ranking(self):
        cache = self.engine.session_cache
        other = dataclasses.replace(SESSION, key="e" * 64)
        key = (other.key, "catalog", "model", "version", b"key")
        cache.put("score", other, {key: (1, None)})
        cache.put("translation", SESSION, {(SESSION.key, "water"): "水"})

        async def call(operation, payload, timeout):
            return ranked_with_digests([1], payload["query"] * 64)

        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        await rank(["a"], ["river"], call, float("inf"), scope)
        await rank(["b"], ["lake"], call, float("inf"), scope)
        with self.assertRaisesRegex(ValueError, "versions disagree"):
            await rank(["a", "c"], ["river", "sea"], call, float("inf"), scope)
        self.assertEqual([key], list(cache.kinds["score"]))
        self.assertEqual(
            "水", cache.get("translation", (SESSION.key, "water"))
        )

    async def test_separate_calls_must_agree_even_without_replay(self):
        async def call(operation, payload, timeout):
            if payload["query"] == "water":
                return ranked_with_digests([1])
            return ranked_with_digests([2], "e" * 64)

        for scope in (None, (SESSION, "catalog")):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                await self.engine.reranker.rank_passages(
                    ["water", "水"], ["river", "河"], call, float("inf"), scope
                )
        self.assertFalse(self.engine.session_cache.kinds["score"])

    async def test_a_partial_order_cannot_replace_scores_from_another_turn(
        self,
    ):
        async def call(operation, payload, timeout):
            self.backend.calls.append((operation, payload, timeout))
            if len(self.backend.calls) == 1:
                return rank_scores([2])
            return {"order": [0], "model_revision": MODEL_REVISION}

        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        await rank(["water"], ["river"], call, float("inf"), scope)
        with self.assertRaises(ValueError):
            await rank(
                ["water", "water"],
                ["river", "lake"],
                call,
                float("inf"),
                scope,
            )
        self.assertEqual([("water", 1), ("water", 1)], self.rerank_calls())

    async def test_splitting_the_same_text_differently_needs_a_new_score(self):
        async def call(operation, payload, timeout):
            self.backend.calls.append((operation, payload, timeout))
            return rank_scores([1])

        for query, passage in (("river", "bankwater"), ("riverbank", "water")):
            await self.engine.reranker.rank_passages(
                [query], [passage], call, float("inf"), (SESSION, "catalog")
            )
        self.assertEqual(2, len(self.rerank_calls()))

    async def test_a_late_score_cannot_enter_the_cache(self):
        clock = [0.0]
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = rank_scores([2])
        original = self.backend.call

        async def late(operation, payload, timeout):
            if operation == "rerank":
                clock[0] += REQUEST_DEADLINE_S
            return await original(operation, payload, timeout)

        self.backend.call = late
        with clock_for_request(clock):
            result = await self.search()
        self.assertEqual("fallback", result["rerank_status"])
        self.assertFalse(self.engine.session_cache.kinds["score"])

    async def test_late_scores_do_not_become_replay_evidence(self):
        clock = [0.0]
        recorded = []

        async def call(operation, payload, timeout):
            clock[0] += REQUEST_DEADLINE_S
            return rank_scores([1])

        with clock_for_request(clock), self.assertRaises(BackendTimeout):
            await self.engine.reranker.rank_passages(
                ["water"],
                ["river"],
                call,
                float("inf"),
                record=lambda *args: recorded.append(args),
            )
        self.assertFalse(recorded)

    async def test_an_expired_ranking_cannot_reuse_cached_passages(self):
        clock = [0.0]
        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        self.backend.rerank = rank_scores([1])
        await rank(
            ["water"], ["river"], self.backend.call, float("inf"), scope
        )
        recorded = []

        def record(*args):
            recorded.append(args)
            clock[0] += REQUEST_DEADLINE_S

        for texts in (["fish"], ["fish", "water"]):
            clock[0] = 0
            recorded.clear()
            with clock_for_request(clock), self.assertRaises(BackendTimeout):
                await rank(
                    texts,
                    ["lake", "river"][: len(texts)],
                    self.backend.call,
                    float("inf"),
                    scope,
                    record,
                )
            self.assertEqual(1, len(recorded))

    async def test_cache_reuse_cannot_start_halfway_through_a_ranking(self):
        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        calls = []

        async def call(operation, payload, timeout):
            calls.append(payload["passages"])
            if len(calls) != 2:
                return rank_scores([1])
            return {
                "order": list(range(len(payload["passages"]))),
                "model_revision": MODEL_REVISION,
            }

        await rank(["water"], ["river"], call, float("inf"), scope)
        await rank(["water"], ["lake"], call, float("inf"), scope)
        await rank(
            ["fish", "water"], ["lake", "river"], call, float("inf"), scope
        )
        self.assertEqual([["lake"], ["river"]], calls[-2:])

    async def test_a_new_engine_never_reuses_scores_from_an_earlier_one(self):
        # A release replaces the API process and its engine. The new one must
        # rank again, even for the same session, catalog and model.
        async def ranked(query: str, score: float):
            self.backend.retrieval = report(query, count=1)
            self.backend.rerank = rank_scores([score])
            self.backend.calls.clear()
            result = await self.engine.search(
                RetrievalRequest(query=query), "test", SESSION
            )
            return result["rerank_scores"], self.rerank_calls()

        self.assertEqual(([2.0], [("氣候", 1)]), await ranked("氣候", 2.0))
        self.assertEqual(([2.0], []), await ranked("氣候", 3.0))
        self.engine = RetrievalEngine(self.backend, self.settings)
        # An engine reads its cache only after a first scored reply.
        self.assertEqual(([1.0], [("海洋", 1)]), await ranked("海洋", 1.0))
        self.assertEqual(([3.0], [("氣候", 1)]), await ranked("氣候", 3.0))

    async def test_cached_scores_evict_the_least_recently_used(self):
        self.backend.rerank = rank_scores([0.0])
        with patch.dict(SIZES, score=2):
            for query, session, expected in (
                ("氣候", SESSION, [("氣候", 1)]),
                (
                    "海洋",
                    dataclasses.replace(SESSION, key="e" * 64),
                    [("海洋", 1)],
                ),
                ("氣候", SESSION, []),
                (
                    "環境",
                    dataclasses.replace(SESSION, key="f" * 64),
                    [("環境", 1)],
                ),
                ("氣候", SESSION, []),
                (
                    "海洋",
                    dataclasses.replace(SESSION, key="e" * 64),
                    [("海洋", 1)],
                ),
            ):
                self.backend.retrieval = report(query, count=1)
                self.backend.calls.clear()
                result = await self.engine.search(
                    RetrievalRequest(query=query), "test", session
                )
                self.assertEqual(1, result["relevant_count"])
                self.assertEqual(expected, self.rerank_calls())

    async def test_expiry_removes_only_the_expired_sessions_scores(self):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = rank_scores([2.0])
        await self.search()
        expires = ScoreCacheSessionKey("a" * 64, SESSION.expires_at_ms - 1000)
        request = RetrievalRequest(query="氣候")
        loop = asyncio.get_running_loop()
        now = loop.time()
        cache = self.engine.session_cache.kinds["score"]
        with (
            patch("depositarai.api.shared.admission.time") as wall,
            patch.object(loop, "time", return_value=now) as clock,
        ):
            wall.time.return_value = expires.expires_at_ms / 1000 - 0.5
            await self.engine.search(request, "test", expires)
            self.assertEqual(
                {SESSION.key, expires.key}, {key[0] for key in cache}
            )
            clock.return_value = now + 0.5
            wall.time.return_value += 0.5
            # The loop queues the due timer behind the first continuation.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual({SESSION.key}, {key[0] for key in cache})
            # A late worker must not put the expired score back.
            self.engine.session_cache.put(
                "score", expires, {(expires.key, 1): 2}
            )
            self.assertEqual({SESSION.key}, {key[0] for key in cache})

    async def test_session_expires_between_two_ranking_groups(self):
        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        calls = []
        with patch("depositarai.api.shared.admission.time") as wall:
            expires = SESSION.expires_at_ms / 1000
            wall.time.return_value = expires - 1

            async def call(operation, payload, timeout):
                calls.append(payload["query"])
                if payload["query"] == "fish":
                    wall.time.return_value = expires
                return rank_scores([1])

            await rank(["water"], ["river"], call, float("inf"), scope)
            await rank(
                ["fish", "water"], ["lake", "river"], call, float("inf"), scope
            )
        self.assertEqual(["water", "fish", "water"], calls)

    async def test_an_ended_session_reuses_no_score(self):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = rank_scores([2.0])
        await self.search()
        self.backend.calls.clear()
        with patch("depositarai.api.shared.admission.time") as clock:
            clock.time.return_value = SESSION.expires_at_ms / 1000
            await self.search()
        self.assertEqual([("氣候", 1)], self.rerank_calls())

    async def test_failed_turn_does_not_keep_scores_from_earlier_groups(self):
        request = RetrievalRequest(query="coral reef", query_zh="珊瑚礁")
        self.mixed_scripts({"coral reef": [2, 1], "珊瑚礁": [0]})
        result = await self.engine.search(request, "test", SESSION)
        self.assertEqual(["rerank_unavailable"], result["warnings"])

        self.mixed_scripts({"coral reef": [2, 1], "珊瑚礁": [0, -7]})
        result = await self.engine.search(request, "test", SESSION)
        self.assertEqual(
            [("coral reef", 2), ("珊瑚礁", 2)], self.rerank_calls()
        )
        self.assertEqual("applied", result["rerank_status"])
        self.assertEqual(3, result["relevant_count"])

        self.backend.calls.clear()
        repeated = await self.engine.search(request, "test", SESSION)
        self.assertEqual([], self.rerank_calls())
        self.assertEqual(result["cards"], repeated["cards"])
        self.assertEqual(result["relevant_count"], repeated["relevant_count"])
