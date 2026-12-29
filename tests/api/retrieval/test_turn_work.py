"""Count requests at the index and model boundaries of one conversation."""

import asyncio
import time
from collections import Counter
from contextlib import nullcontext
from unittest.mock import patch

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval import candidates
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.admission import FairQueue, ScoreCacheSessionKey
from depositarai.api.shared.backend_contract import before_deadline
from depositarai.catalog import embedding
from depositarai.reranker.contract import MODEL_REVISION
from tests.api.retrieval.fixtures.search import ids
from tests.api.retrieval.test_choice_search import (
    MAP,
    IndexServer,
    SealedSearch,
)
from tests.support.dataset_fixtures import (
    formats,
    ranked_with_digests,
)

# Index requests, embedding batches, texts embedded, planner, translator,
# reranker. Each row counts only the indicated turn, in the same session.
WORK = {
    "Search in English": (2, 1, 1, 1, 1, 1),
    "Search in Chinese": (4, 1, 2, 1, 1, 2),
    "Keep only CSV files": (4, 1, 2, 1, 0, 0),
    "Count datasets in the catalog": (0, 0, 0, 1, 0, 0),
    "Count CSV datasets on the map": (1, 0, 0, 1, 0, 0),
    "Load more results": (4, 1, 2, 0, 0, 0),
    "Search when the queue is full": (2, 1, 1, 0, 0, 0),
    "Restore the first search": (2, 1, 1, 0, 0, 0),
}
COLUMNS = (
    "index requests",
    "embedding batches",
    "texts embedded",
    "planner calls",
    "translator calls",
    "reranker calls",
)


class WithdrawalTests(SealedSearch):
    def test_a_withdrawn_publisher_cannot_be_suggested(self):
        self.publish(
            {
                name: {
                    "title": "Rain",
                    "organization": {"title": name, "id": name, "name": name},
                }
                for name in ("bay", "hill", "city")
            }
        )
        _, withdrawn, _ = self.engine.search.facets.bundle.by_id
        request = RetrievalRequest(
            query="Rain", conditions={"publisher": formats(["bay"])}
        )
        with patch.object(candidates, "withdrawals") as listed:
            listed.return_value.ids = {withdrawn}
            result = asyncio.run(self.engine.search.search(request, "a" * 32))
        self.assertEqual(["city"], result["alternatives"]["publisher"])


class SearchWorkTests(SealedSearch):
    def setUp(self):
        super().setUp()
        self.publish(
            {
                f"station-{n}": {
                    "title": "Rain and water quality" if n % 2 else "水質",
                    "tags": [],
                    "notes": "",
                    "spatial": {"type": "Point", "coordinates": [121.5, 24.5]},
                    **({"resources": [{"format": "PDF"}]} if n == 0 else {}),
                }
                for n in range(12)
            }
        )
        self.station_ids = list(self.engine.search.facets.bundle.by_id)
        expiry = int(time.time() * 1000) + 60_000
        self.session = ScoreCacheSessionKey("test", expiry)
        self.runner = self.enterContext(asyncio.Runner())
        self.backend.english = {"topic_en": ["water quality"]}
        self.all_stations = TurnRequest(query="找水質資料", top_k=12)
        prefix = embedding.QUERY_PREFIX
        self.water_batch = [[prefix + "水質", prefix + "water quality"]]

    def turn(self, request, *, full=False, **plan):
        backend = self.backend
        backend.plan = {"kind": "new_search", **plan}
        backend.calls.clear()
        backend.requests.clear()
        backend.embeddings.clear()

        async def run():
            slot = self.engine.slots.claim("holder") if full else nullcontext()
            async with slot:
                return await self.engine.turn(
                    request, "test", "guest", session=self.session
                )

        return self.runner.run(run())

    def check_work(self, turn):
        calls = Counter(op for op, *_ in self.backend.calls)
        batches = self.backend.embeddings
        actual = (
            len(self.requests),
            len(batches),
            sum(map(len, batches)),
            calls["conversation_plan"],
            calls["conversation_translate"],
            calls["rerank"],
        )
        counts = zip(COLUMNS, WORK[turn], actual, strict=True)
        for name, expected, count in counts:
            with self.subTest(turn=turn, work=name):
                self.assertEqual(expected, count)

    def test_work_per_turn(self):
        rain = TurnRequest(query="Find rain")
        first = self.turn(rain, topic="rain")
        self.check_work("Search in English")
        self.assertEqual(
            [[embedding.QUERY_PREFIX + "rain"]], self.backend.embeddings
        )

        chinese = self.turn(TurnRequest(query="找水質資料"), topic="水質")
        self.check_work("Search in Chinese")
        self.assertEqual(self.water_batch, self.backend.embeddings)

        csv = self.turn(
            TurnRequest(
                query="CSV only",
                state=chinese.state,
                previous_search=chinese.retrieval_text,
            ),
            kind="refine",
            roles={"CSV": "include"},
        )
        self.check_work("Keep only CSV files")
        self.assertEqual(11, csv.search.candidate_count)
        self.assertEqual(["CSV"], csv.state.formats.include)

        count = self.turn(
            TurnRequest(query="水質資料集有幾筆？"), kind="count", topic="水質"
        )
        self.check_work("Count datasets in the catalog")
        self.assertEqual("catalog_count", count.reason)
        self.assertIn("12", count.followup_notice)

        area = self.turn(
            TurnRequest(
                query="How many of these are CSV?",
                state=SearchState(browse=True, place=MAP),
            ),
            kind="count",
            roles={"CSV": "include"},
        )
        self.check_work("Count CSV datasets on the map")
        self.assertEqual("catalog_count", area.reason)
        self.assertIs(self.requests[0]["_source"], False)
        self.assertIn("11", area.followup_notice)

        more = self.turn(
            ConditionEditRequest(
                edit={"op": "repeat"},
                state=csv.state,
                top_k=10,
                retrieval_text=csv.retrieval_text,
                previous_message="CSV only",
                previous_dataset_ids=ids(csv),
            )
        )
        self.check_work("Load more results")
        self.assertEqual(self.water_batch, self.backend.embeddings)
        self.assertEqual(10, len(more.search.cards))
        self.assertEqual("applied", more.search.rerank_status)
        self.assertNotIn("vector_recall_unavailable", more.search.warnings)
        self.assertEqual(ids(csv), ids(more)[:5])

        self.engine.slots = FairQueue(waiting=0)
        plain = self.turn(rain, full=True)
        self.assertEqual("degraded", plain.status)
        self.check_work("Search when the queue is full")

        restored = self.turn(
            ConditionEditRequest(
                edit={"op": "restore", "state": first.state},
                state=csv.state,
                retrieval_text=first.retrieval_text,
            )
        )
        self.check_work("Restore the first search")
        self.assertEqual(ids(first), ids(restored))
        self.assertEqual(first.state, restored.state)

    def test_a_missing_model_digest_cannot_join_verified_scores(self):
        request = RetrievalRequest(query="rain")
        search = self.engine.search.search
        first = self.runner.run(search(request, "test", self.session))
        self.assertEqual("applied", first["rerank_status"])
        with patch(
            "tests.api.retrieval.test_choice_search.rank_scores",
            side_effect=ranked_with_digests,
        ):
            changed = RetrievalRequest(query="rain", query_zh="水質")
            page = self.runner.run(search(changed, "test", self.session))
        self.assertEqual("fallback", page["rerank_status"])
        self.assertIsNone(page["rerank_scores"])

    def test_an_order_only_group_stops_score_reuse_in_the_next_group(self):
        rank = self.engine.search.reranker.rank_passages
        scope = (self.session, "catalog")
        calls = []

        async def model(operation, payload, timeout):
            calls.append(payload["query"])
            if len(calls) == 1:
                return ranked_with_digests([1])
            return {"order": [0], "model_revision": MODEL_REVISION}

        end = float("inf")
        self.runner.run(rank(["rain"], ["river"], model, end, scope))
        with self.assertRaises(ValueError):
            self.runner.run(
                rank(["水", "rain"], ["河", "river"], model, end, scope)
            )
        self.assertEqual(["rain", "水", "rain"], calls)

    def test_the_parent_deadline_also_limits_cached_rankings(self):
        request = RetrievalRequest(query="rain")
        search = self.engine.search.search
        self.runner.run(search(request, "test", self.session))
        now = [100.0]
        original = self.backend.call

        async def recall(*args):
            reply = await original(*args)
            now[0] = 102.0
            return reply

        with (
            patch("time.monotonic", lambda: now[0]),
            patch.object(self.backend, "call", recall),
            before_deadline(101.0),
        ):
            page = asyncio.run(search(request, "test", self.session))
        self.assertEqual("fallback", page["rerank_status"])
        self.assertIn("rerank_timeout", page["warnings"])

    def test_retry_reuses_translation_after_a_failed_index_request(self):
        original = IndexServer._search

        def fail_keywords(client, body):
            response = original(client, body)
            if "multi_match" in body["query"]["bool"]["must"][0]:
                response["timed_out"] = True
            return response

        with patch.object(IndexServer, "_search", fail_keywords):
            failed = self.turn(self.all_stations, topic="水質")
            self.assertEqual("unavailable", failed.status)
            self.assertIsNone(failed.search)
            self.assertFalse(failed.state.has_search)
        result = self.turn(self.all_stations, topic="水質")
        self.assertEqual("ok", result.status)
        self.assertEqual(self.water_batch, self.backend.embeddings)
        self.assertEqual(self.station_ids, ids(result))
        self.assertEqual("applied", result.search.rerank_status)
        calls = Counter(op for op, *_ in self.backend.calls)
        self.assertEqual(0, calls["conversation_translate"])

    def test_a_late_vector_failure_leaves_only_keyword_hits(self):
        original = IndexServer._search
        vectors = 0

        def fail_second_vector(client, body):
            nonlocal vectors
            response = original(client, body)
            hits = response["hits"]["hits"]
            if "nested" in body["query"]["bool"]["must"][0]:
                vectors += 1
                response["timed_out"] = vectors == 2
                hits[:] = hits[-1:]
            else:
                hits.pop()
            response["hits"]["total"]["value"] = len(hits)
            return response

        with patch.object(IndexServer, "_search", fail_second_vector):
            reply = self.turn(self.all_stations, topic="水質")
        self.assertEqual(2, vectors)
        self.assertEqual(4, len(self.requests))
        self.assertIn("vector_recall_unavailable", reply.search.warnings)
        self.assertEqual(self.station_ids[:-1], ids(reply))
        retried = self.turn(self.all_stations, topic="水質")
        self.assertEqual(self.water_batch, self.backend.embeddings)
        self.assertEqual(self.station_ids, ids(retried))
        self.assertNotIn("vector_recall_unavailable", retried.search.warnings)
