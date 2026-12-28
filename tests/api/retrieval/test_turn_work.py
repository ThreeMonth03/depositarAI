"""Count requests at the index and model boundaries of one conversation."""

import asyncio
import time
from collections import Counter
from contextlib import nullcontext
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation import catalog_answers
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval import candidates
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.admission import FairQueue, ScoreCacheSessionKey
from depositarai.api.shared.backend_contract import before_deadline
from depositarai.api.shared.catalog import clear, lookups, public_keys
from depositarai.api.shared.catalog_limits import MAX_PUBLIC_KEYS
from depositarai.catalog import embedding
from depositarai.catalog.errors import BundleError
from depositarai.eligibility import EligibilityError
from depositarai.reranker.contract import MODEL_REVISION
from tests.api.retrieval.test_choice_search import (
    MAP,
    IndexServer,
    SealedSearch,
)
from tests.support.dataset_fixtures import formats, ranked_with_digests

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


def ids(reply):
    return [card.dataset_id for card in reply.search.cards]


class FileReferenceTests(SealedSearch):
    def setUp(self):
        super().setUp()
        self.addCleanup(clear)
        self.runner = self.enterContext(asyncio.Runner())
        self.filename = "Tide_gauge_2019_v2.csv"
        self.chinese = "施工檢查表_112年7月.pdf"
        names = [
            [
                "shared.csv",
                "shared.csv",
                "unknown.abc",
                "folder/a.csv",
                r"folder\b.csv",
                ".csv",
                "rain.2025.csv",
            ],
            [self.filename, "SHARED.CSV", "臺南.csv", "pair.csv"],
            [self.chinese, "shared.csv", "pair.csv", "rain.2024.csv"],
            [],
        ]
        self.publish(
            {
                f"station-{n}": {
                    "title": self.filename if n == 0 else f"Station {n}",
                    "resources": [
                        {"name": name, "format": "CSV"}
                        for name in [*files, "common.csv"]
                    ],
                }
                for n, files in enumerate(names)
            }
        )
        self.owners = list(self.engine.search.facets.bundle.by_id)
        public_keys(self.settings)

    def reference(self, query):
        return self.runner.run(catalog_answers.reference(self.settings, query))

    def test_filename_wins_over_title_without_interpreting_dates(self):
        for query, owner in (
            (self.filename, self.owners[1]),
            ('  "TIDE_GAUGE_2019_V2.CSV"  ', self.owners[1]),
            (f"「{self.chinese}」", self.owners[2]),
            ("台南．ＣＳＶ", self.owners[1]),
        ):
            with self.subTest(query):
                self.backend.calls.clear()
                reply = self.runner.run(
                    self.engine.turn(TurnRequest(query=query), "test")
                )
                self.assertEqual("ok", reply.status)
                self.assertEqual(owner, ids(reply)[0])
                self.assertIsNone(reply.state.time)
                self.assertIsNone(reply.state.formats)
                self.assertNotIn(
                    "conversation_plan", [op for op, *_ in self.backend.calls]
                )

    def test_count_follows_a_filename_to_its_new_owner(self):
        self.backend.plan = {"kind": "count"}
        question = TurnRequest(
            query="How many of these are there?",
            state=SearchState(topic=self.filename),
        )
        count = self.runner.run(self.engine.turn(question, "count"))
        self.assertIn("1 dataset matches", count.message)
        selection = count.count_selection
        opening = ConditionEditRequest(
            state=question.state,
            edit={"op": "restore", "state": selection.scope},
            count_selection=selection,
        )
        self.publish(
            {
                "station-0": {
                    "resources": [{"name": self.filename, "format": "CSV"}],
                },
                "station-1": {},
            }
        )
        page = self.runner.run(self.engine.turn(opening, "page"))
        self.assertEqual([self.owners[0]], ids(page))
        self.assertEqual(count.message, page.followup_notice)

        self.publish({"station-0": {}, "station-1": {}})
        missing = self.runner.run(self.engine.turn(opening, "missing"))
        self.assertIsNone(missing.search)
        self.assertEqual("clarification_required", missing.status)
        self.assertIn("no longer in the catalog", missing.message)
        chinese = selection.model_copy(update={"lang": 0})
        retry = opening.model_copy(update={"count_selection": chinese})
        missing = self.runner.run(self.engine.turn(retry, "missing"))
        self.assertIsNone(missing.search)
        self.assertIn("目錄裡已經沒有", missing.message)

    def test_load_more_keeps_filename_owners_ahead_of_titles(self):
        for query, owners in (
            (self.filename, self.owners[1:2]),
            ("pair.csv", self.owners[1:3]),
        ):
            with self.subTest(query=query):
                first = self.runner.run(
                    self.engine.turn(TurnRequest(query=query, top_k=1), "one")
                )
                self.assertIn(ids(first)[0], owners)
                more = self.runner.run(
                    self.engine.turn(
                        ConditionEditRequest(
                            edit={"op": "repeat"},
                            state=first.state,
                            retrieval_text=first.retrieval_text,
                            previous_message=query,
                            previous_dataset_ids=ids(first),
                            top_k=4,
                        ),
                        "more",
                    )
                )
                self.assertCountEqual(owners, ids(more)[: len(owners)])

    def test_a_file_reference_keeps_its_filters_without_removal_advice(self):
        request = ConditionEditRequest(
            state=SearchState(topic=self.filename, formats=formats(["PDF"])),
            edit={"op": "repeat"},
            previous_message=self.filename,
            previous_dataset_ids=[self.owners[1]],
        )
        reply = self.runner.run(self.engine.turn(request, "test"))
        self.assertEqual([], ids(reply))
        self.assertFalse(reply.search.filter_suggestions)

    def test_two_owners_lead_the_same_reply(self):
        reply = self.runner.run(
            self.engine.turn(TurnRequest(query="pair.csv"), "test")
        )
        self.assertEqual("ok", reply.status)
        self.assertCountEqual(self.owners[1:3], ids(reply)[:2])

    def test_shared_names_count_distinct_owners_before_withdrawals(self):
        self.assertNotIn("common.csv", lookups(self.settings).files)
        self.assertEqual(
            tuple(self.owners[:MAX_PUBLIC_KEYS]), self.reference("shared.csv")
        )
        self.assertEqual((), self.reference("common.csv"))
        with patch.object(
            catalog_answers,
            "withdrawals",
            return_value=SimpleNamespace(ids={self.owners[1]}),
        ):
            self.assertEqual((), self.reference(self.filename))
            self.assertEqual(
                (self.owners[0], self.owners[2]), self.reference("shared.csv")
            )
            self.assertEqual((), self.reference("common.csv"))

    def test_a_fifth_owner_cannot_revive_an_overflowed_filename(self):
        self.publish(
            {
                f"station-{n}": {
                    "resources": [{"name": "common.csv", "format": "CSV"}]
                }
                for n in range(MAX_PUBLIC_KEYS + 2)
            }
        )
        self.assertEqual((), self.reference("common.csv"))

    def test_only_the_whole_known_name_resolves(self):
        for query in (
            "find " + self.filename,
            self.filename + " please",
            f"「{self.chinese}」 資料",
            "unknown.abc",
            "folder/a.csv",
            r"folder\b.csv",
            ".csv",
            "a.csv",
            "missing.csv",
            "station-0",
        ):
            with self.subTest(query):
                self.assertEqual((), self.reference(query))

    def test_only_the_complete_base_name_identifies_the_owner(self):
        self.assertEqual(
            (self.owners[0],), self.reference('" rain.2025.csv "')
        )
        self.assertEqual((self.owners[2],), self.reference("rain.2024.csv"))
        self.assertEqual((), self.reference("rain.2025.pdf"))
        index = lookups(self.settings)
        self.assertIs(index, lookups(self.settings))
        self.assertIs(index.keys, public_keys(self.settings))
        self.assertIsInstance(index.files, MappingProxyType)

    def test_a_failed_read_cannot_reveal_file_owners(self):
        for name, error in (
            ("lookups", BundleError),
            ("withdrawals", EligibilityError),
            ("withdrawals", OSError),
        ):
            with (
                self.subTest(name=name, error=error),
                patch.object(catalog_answers, name, side_effect=error),
            ):
                self.assertEqual((), self.reference(self.filename))
        with (
            patch.object(catalog_answers, "lookups", side_effect=TypeError),
            self.assertRaises(TypeError),
        ):
            self.reference(self.filename)

    def test_a_repeat_resolves_only_current_owners(self):
        def repeat():
            return self.runner.run(
                catalog_answers.looked_up(
                    self.settings, "pair.csv", self.owners[1:3]
                )
            )

        self.assertEqual(self.owners[1:3], repeat())
        with patch.object(
            catalog_answers,
            "withdrawals",
            return_value=SimpleNamespace(ids={self.owners[1]}),
        ):
            self.assertEqual([self.owners[2]], repeat())

    def test_count_opens_only_the_file_owners_even_with_a_title_match(self):
        self.backend.plan = {"kind": "count"}
        state = SearchState(topic=self.filename)
        question = TurnRequest(query="How many of these?", state=state)
        count = self.runner.run(self.engine.turn(question, "count"))
        self.assertNotIn(
            "conversation_translate", [op for op, *_ in self.backend.calls]
        )
        page = self.runner.run(
            self.engine.turn(
                ConditionEditRequest(
                    state=state,
                    edit={"op": "repeat"},
                    count_selection=count.count_selection,
                ),
                "page",
            )
        )
        self.assertEqual([self.owners[1]], ids(page))
        self.assertEqual(count.message, page.followup_notice)

    def test_full_queue_still_searches_plainly(self):
        self.engine.slots = FairQueue(waiting=0)

        async def search():
            async with self.engine.slots.claim("holder"):
                return await self.engine.turn(
                    TurnRequest(query=self.filename), "test", "guest"
                )

        reply = self.runner.run(search())
        self.assertEqual("degraded", reply.status)
        self.assertEqual(self.filename, reply.state.topic)
        self.assertEqual(
            ["scope", "retrieve"], [op for op, *_ in self.backend.calls]
        )
        self.assertNotIn("exact_ids", self.backend.calls[-1][1])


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
        self.assertIn("12", count.message)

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
        self.assertIn("11", area.message)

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
