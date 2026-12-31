"""Test fusion and retrieval with an injected client boundary."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Event, get_ident
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval import pipeline
from depositarai.api.retrieval.pipeline import retrieve_with_embedding
from depositarai.api.shared import backend_contract
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.api.shared.backend_contract import CallDeadline
from depositarai.api.shared.stage_contract import TurnStages
from depositarai.api.shared.stages import MAX_STAGE_BYTES, capture_stages
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.operations.shared.paths import repository_root
from tests.support.recall_fixture import BareIndex, retrieve


class PipelineTests(unittest.TestCase):
    def test_fusion_matches_recorded_outputs(self):
        # Recorded once with the former pinned joiner, version 3.1.1.
        path = repository_root() / "tests/support/fixture_data/rrf.json"
        for case in json.loads(path.read_text(encoding="utf-8")):
            with self.subTest(case=case["case"]):
                rows = pipeline._reciprocal_rank_fusion(case["rankings"])
                self.assertEqual(
                    case["expected"],
                    [[row.id, row.score] for row in rows[: case["top_k"]]],
                )

    def test_translations_keep_each_leader_in_fused_order(self):
        legs = [
            [(str(i), 1.0) for i in range(start, start + 20)]
            for start in range(0, 80, 20)
        ]
        for shared in (19, 20):
            alternate = [
                leg[:shared] + [(str(100 + n), 1.0)] * (20 - shared)
                for n, leg in enumerate(legs[2:])
            ]
            lists = legs + alternate
            full = pipeline._reciprocal_rank_fusion(lists)
            self.assertEqual(2 * shared, [h.id for h in full].index("0"))
            pool = pipeline._fuse(lists, 40, None)
            self.assertEqual(40, len(pool))
            self.assertLessEqual({"0", "20", "40", "60"}, {h.id for h in pool})
            self.assertEqual(pool, [h for h in full if h in pool])
            if shared == 20:
                self.assertEqual(2, len(set(full[:40]) - set(pool)))

    def test_a_two_slot_map_keeps_an_unknown_behind_two_matches(self):
        hits = [("a", 3.0), ("b", 2.0), ("c", 1.0)]
        pool = pipeline._fuse(
            [hits, hits], 2, frozenset("ab"), reserve_unknown=True
        )
        self.assertEqual(["a", "c"], [hit.id for hit in pool])

    def test_leaders_follow_id_and_area_reservations(self):
        lists = [[(key, 1.0) for key in "abcde"], [("f", 1.0)]]
        pool = pipeline._fuse(lists, 3, frozenset("d"), exact_ids=("e",))
        self.assertEqual(["a", "d", "e"], [hit.id for hit in pool])

    def test_exact_only_hit_reaches_reranking_in_fused_order(self):
        # Both ordinary branches agree on every hit, so an exact-only record
        # would fall past the candidate cutoff even with its own RRF vote.
        normal = [("first", 4.0), ("second", 3.0), ("third", 2.0)]
        conditions = {"time": {"start": "2024", "end": "2024"}}

        class Client(BareIndex):
            exact_urls = ("https://data.depositar.io/dataset/76576",)

            def retrieve(self, query, checked, branch, vector):
                return normal

            def exact_recall(self, query, checked):
                self.exact_request = (query, checked)
                return [("76576", 1.0)]

        client = Client()
        rows, found = retrieve(
            client, ["rephrased topic"], conditions, [[1.0]], 2
        )
        self.assertEqual(client.exact_request, ("rephrased topic", conditions))
        self.assertEqual(found["exact"], ["76576"])
        self.assertEqual([row.id for row in rows], ["first", "76576"])
        self.assertGreater(rows[0].score, rows[1].score)

        client.exact_urls = ()
        rows, found = retrieve(
            client, ["rephrased topic"], conditions, [[1.0]], 2
        )
        self.assertNotIn("exact", found)
        self.assertEqual([row.id for row in rows], ["first", "second"])

    def test_verified_exact_recall_survives_query_embedding_failure(self):
        conditions = {"time": {"start": "2024", "end": "2024"}}

        class Client(BareIndex):
            exact_urls = ("https://data.depositar.io/dataset/76576",)

            def embed(self, queries):
                raise BackendFailure("embedding unavailable")

            def retrieve(self, query, checked, branch, vector):
                return [("keyword", 2.0), ("another-keyword", 1.0)]

            def exact_recall(self, query, checked):
                self.exact_request = (query, checked)
                return [("76576", 1.0)]

        client = Client()
        rows, found, fallback = retrieve_with_embedding(
            client, ["rephrased topic"], conditions, 2
        )
        self.assertTrue(fallback)
        self.assertEqual(client.exact_request, ("rephrased topic", conditions))
        self.assertEqual(found["exact"], ["76576"])
        self.assertEqual(found["vector"], [])
        self.assertEqual([row.id for row in rows], ["keyword", "76576"])

    def test_trace_keeps_each_form_and_its_actual_fusion_without_extra_calls(
        self,
    ):
        lexical = "00000000-0000-4000-8000-000000000001"
        vector = "00000000-0000-4000-8000-000000000002"
        calls = []

        class Client(BareIndex):
            def embed(self, queries):
                calls.append("embed")
                return [[1.0] for _ in queries]

            def retrieve(self, query, conditions, branch, _vector):
                calls.append((query, branch, conditions))
                return (
                    [(lexical, 4.0)]
                    if branch == "lexical"
                    else [(vector, 0.75)]
                )

        plain, plain_branches, fallback = retrieve_with_embedding(
            Client(), ["water", "水質"], {}, 2
        )
        self.assertFalse(fallback)
        count = len(calls)
        with capture_stages(True) as trace:
            traced, traced_branches, fallback = retrieve_with_embedding(
                Client(), ["water", "水質"], {}, 2
            )
        self.assertFalse(fallback)
        stages = trace.turn_data()
        self.assertEqual(2 * count, len(calls))
        self.assertEqual(plain_branches, traced_branches)
        self.assertEqual(
            [(item.id, item.score) for item in plain],
            [(item.id, item.score) for item in traced],
        )
        self.assertEqual(
            [(item.id, item.score) for item in traced],
            [(item["dataset_id"], item["score"]) for item in stages["rrf"]],
        )
        for branch, identifier, score in (
            ("bm25", lexical, 4.0),
            ("vector", vector, 0.75),
        ):
            self.assertEqual("executed", stages["status"][branch])
            self.assertEqual(
                [
                    {
                        "form": form,
                        "candidates": [
                            {"dataset_id": identifier, "score": score}
                        ],
                    }
                    for form in range(2)
                ],
                stages[branch],
            )

    def test_trace_keeps_place_with_the_other_conditions(self):
        key = "00000000-0000-4000-8000-000000000001"
        parts = dict.fromkeys(
            ("time", "formats", "extensions", "place", *CATALOG_FIELDS),
            "match",
        )
        with capture_stages(True) as trace:
            assert trace is not None
            trace.checked_conditions(
                [key], {key: "match"}, {key: parts}, {key}
            )
        stages = TurnStages.model_validate(trace.turn_data())
        self.assertEqual(parts, stages.conditions[0].parts)

    def test_trace_keeps_all_area_hits_and_index_checks(self):
        ids = iter(f"00000000-0000-4000-8000-{n:012d}" for n in range(323))
        with capture_stages(True) as trace:
            assert trace is not None
            for branch in ("bm25", "vector"):
                for form in range(4):
                    checked = [next(ids) for _ in range(40)]
                    for key in checked:
                        trace.checked_index(key, "unknown")
                    hits = [(key, 1.0) for key in checked[:30]]
                    trace.recalled(branch, form, hits, 4)
            for key in ids:
                trace.checked_index(key, "match")
            candidates = list(trace.index_filter)[:40]
            states = dict.fromkeys(candidates, "unknown")
            parts = {key: {"place": "unknown"} for key in candidates}
            trace.checked_conditions(
                candidates, states, parts, set(candidates)
            )
            trace.ranked([{"dataset_id": key} for key in candidates], {})
        data = trace.turn_data()
        for branch in ("bm25", "vector"):
            self.assertEqual(
                [30] * 4, [len(row["candidates"]) for row in data[branch]]
            )
        stages = TurnStages.model_validate(data)
        self.assertEqual(323, len(stages.index_filter))
        self.assertLessEqual(
            len(stages.model_dump_json().encode()), MAX_STAGE_BYTES
        )

    def test_keyword_failure_returns_before_vector_drains(self):
        entered, release = Event(), Event()
        slots = BoundedSemaphore(1)
        error = BackendTimeout("keyword deadline")
        vector_calls = []

        class Client(BareIndex):
            def embed(self, queries):
                entered.set()
                release.wait()
                return [[1.0] for _ in queries]

            def retrieve(self, query, conditions, branch, vector):
                if branch == "lexical":
                    if not entered.wait(2):
                        raise AssertionError("embedding never started")
                    raise error
                vector_calls.append(query)
                raise AssertionError("cancelled vector arm called the index")

        with (
            patch.object(pipeline, "_vector_slots", slots),
            ThreadPoolExecutor(max_workers=1) as worker,
        ):
            pending = worker.submit(
                retrieve_with_embedding, Client(), ["first", "later"], {}, 5
            )
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaises(BackendTimeout) as caught:
                    pending.result(timeout=20)
                self.assertIs(error, caught.exception)
                self.assertFalse(slots.acquire(blocking=False))
            finally:
                release.set()
            self.assertTrue(slots.acquire(timeout=2))
            slots.release()
            self.assertEqual([], vector_calls)

    def test_keywords_run_while_embedding_is_in_flight(self):
        embedding_started, lexical_started = Event(), Event()
        caller = get_ident()
        calls = []

        class Client(BareIndex):
            def embed(self, queries):
                calls.append(("embed", tuple(queries), get_ident()))
                embedding_started.set()
                if not lexical_started.wait(2):
                    raise AssertionError("keyword search waited for embedding")
                return [[1.0]]

            def retrieve(self, query, conditions, branch, vector):
                if branch == "lexical" and not embedding_started.wait(2):
                    raise AssertionError("embedding was not started")
                calls.append((branch, query, get_ident()))
                if branch == "lexical":
                    lexical_started.set()
                return [("shared", 1.0)]

        rows, _, fallback = retrieve_with_embedding(Client(), ["水質"], {}, 20)
        self.assertFalse(fallback)
        self.assertEqual(["shared"], [row.id for row in rows])
        self.assertEqual(("lexical", "水質", caller), calls[1])
        self.assertNotEqual(caller, calls[0][2])
        self.assertEqual(("vector", "水質", calls[0][2]), calls[2])

    def test_empty_vector_branch_with_eligible_hits_is_degraded(self):
        class Client(BareIndex):
            def embed(self, queries):
                return [[1.0] * 768 for _ in queries]

            def retrieve(self, query, conditions, branch, vector):
                return [(query, 1.0)] if branch == "lexical" else []

        with self.assertLogs(pipeline.LOGGER, "WARNING"):
            rows, _, fallback = retrieve_with_embedding(
                Client(), ["water"], {}, 1
            )
        self.assertTrue(fallback)
        self.assertEqual(["water"], [row.id for row in rows])

    def test_empty_filtered_results_and_partial_vector_hits_are_normal(self):
        class Client(BareIndex):
            def embed(self, queries):
                return [[1.0] * 768 for _ in queries]

            def retrieve(self, query, conditions, branch, vector):
                if conditions or (branch == "vector" and query == "water"):
                    return []
                return [(query, 1.0)]

        for filters in ({"formats": ["CSV"]}, {}):
            rows, found, fallback = retrieve_with_embedding(
                Client(), ["water", "水"], filters, 2
            )
            self.assertFalse(fallback)
            self.assertEqual([] if filters else ["水"], found["vector"])
            self.assertEqual(bool(rows), not filters)

    def test_vector_failure_keeps_keyword_hits_and_records_warning(self):
        class Client(BareIndex):
            def embed(self, queries):
                raise BackendFailure("private embedding failure")

            def retrieve(self, query, conditions, branch, vector):
                if branch != "lexical":
                    raise AssertionError(
                        "vector lookup after embedding failure"
                    )
                return [(query, 1.0)]

        with (
            capture_stages(True) as trace,
            self.assertLogs(pipeline.LOGGER, "WARNING") as logs,
            patch(
                "depositarai.http_server.request_audit.correlation_headers",
                return_value={"X-Request-ID": "a" * 32},
            ),
        ):
            rows, found, fallback = retrieve_with_embedding(
                Client(), ["first", "later"], {}, 2
            )
        self.assertTrue(fallback)
        self.assertEqual(["first", "later"], [row.id for row in rows])
        self.assertEqual({"lexical": ["first", "later"], "vector": []}, found)
        self.assertEqual(
            [
                {
                    "event": "retrieval_degraded",
                    "request_id": "a" * 32,
                    "stage": "vector",
                    "fallback": "keyword",
                }
            ],
            [json.loads(record.getMessage()) for record in logs.records],
        )
        stages = trace.turn_data()
        self.assertEqual("vector", stages["first_recall_failure"])
        self.assertEqual("failed", stages["status"]["vector"])
        self.assertEqual("executed", stages["status"]["bm25"])

    def test_vector_timeout_and_saturation_keep_required_recall(self):
        for slow_branch in ("embed", "vector"):
            with self.subTest(slow_branch=slow_branch):
                self.check_vector_timeout(slow_branch)

    def check_vector_timeout(self, slow_branch):
        entered, release = Event(), Event()
        now = 0.0
        test = self
        slots = BoundedSemaphore(1)
        calls = []

        class Client(BareIndex):
            def embed(self, queries):
                calls.append("embed")
                if slow_branch == "embed" and not release.is_set():
                    entered.set()
                    release.wait()
                return [[1.0] for _ in queries]

            def retrieve(self, query, conditions, branch, vector):
                nonlocal now
                calls.append(branch)
                if branch == "vector" and not release.is_set():
                    entered.set()
                    release.wait()
                elif branch == "lexical" and not release.is_set():
                    # Expire only the optional arm, once it owns its slot.
                    test.assertTrue(entered.wait(20))
                    now = 0.2
                return [(branch, 1.0)]

        client = Client()
        clock = SimpleNamespace(monotonic=lambda: now)
        result = pipeline.Future.result

        def check_timeout(future, timeout=None):
            if not release.is_set():
                self.assertEqual(0, timeout)
            return result(future, timeout=timeout)

        with patch.object(pipeline, "_vector_slots", slots):
            with (
                patch.object(backend_contract, "time", clock),
                patch.object(pipeline, "_VECTOR_BUDGET_S", 0.2),
                patch.object(pipeline.Future, "result", check_timeout),
            ):
                try:
                    deadline = CallDeadline(2)
                    rows, _, fallback = deadline.run(
                        retrieve_with_embedding, client, ["keyword"], {}, 2
                    )
                    self.assertTrue(entered.is_set())
                    self.assertTrue(fallback)
                    self.assertEqual(["lexical"], [row.id for row in rows])
                    self.assertGreater(deadline.remaining(), 0)
                    self.assertFalse(slots.acquire(blocking=False))
                    _, _, fallback = retrieve_with_embedding(
                        client, ["keyword"], {}, 2
                    )
                    self.assertTrue(fallback)
                finally:
                    release.set()
            self.assertTrue(slots.acquire(timeout=2))
            slots.release()

            # The first search after the worker drains gets vector hits back.
            rows, found, fallback = retrieve_with_embedding(
                client, ["keyword"], {}, 2
            )
            self.assertFalse(fallback)
            self.assertEqual(["vector"], found["vector"])
            self.assertEqual(["lexical", "vector"], [row.id for row in rows])
        expected = ["embed", "lexical", "lexical"]
        if slow_branch == "vector":
            expected.append("vector")
        expected.extend(["embed", "lexical", "vector"])
        self.assertCountEqual(expected, calls)

    def test_both_branches_receive_exact_same_conditions_and_fuse(self):
        calls = []

        class Client(BareIndex):
            def retrieve(self, query, conditions, branch, vector):
                calls.append((query, conditions, branch, vector))
                return [("shared", 1), (branch, 0.5)]

        conditions = {"time": {"start": "2025", "end": "2025"}}
        rows, branches = retrieve(
            Client(), ["水質"], conditions, [[1.0] * 768], 20
        )
        self.assertEqual(rows[0].id, "shared")
        self.assertEqual(len(rows), 3)
        self.assertEqual(set(branches), {"lexical", "vector"})
        self.assertEqual({r[2] for r in calls}, {"lexical", "vector"})
        self.assertTrue(all(r[1] == conditions for r in calls))

    def test_each_query_text_searches_both_branches_with_its_vector(self):
        calls = []

        class Client(BareIndex):
            def retrieve(self, query, conditions, branch, vector):
                calls.append(
                    (query, branch, None if vector is None else vector[0])
                )
                return [(query + "-" + branch, 1.0)]

        rows, branches = retrieve(
            Client(), ["水質", "water quality"], {}, [[1.0], [2.0]], 20
        )
        self.assertEqual(
            [
                ("水質", "lexical", None),
                ("water quality", "lexical", None),
                ("水質", "vector", 1.0),
                ("water quality", "vector", 2.0),
            ],
            calls,
        )
        # Every ranking counts equally; ties keep the fixed order.
        self.assertEqual(
            [
                "水質-lexical",
                "水質-vector",
                "water quality-lexical",
                "water quality-vector",
            ],
            [row.id for row in rows],
        )
        self.assertEqual(
            ["水質-lexical", "water quality-lexical"], branches["lexical"]
        )
        with self.assertRaises(ValueError):
            retrieve(Client(), ["水質", "water quality"], {}, [[1.0]], 20)

    def test_a_hit_only_one_branch_ranks_late_is_kept_within_twice(self):
        # Each branch returns 20 different hits. Fusion's first 20 hold the
        # best 10 of each, so the keyword branch's 17th needs 40.
        class Client(BareIndex):
            def retrieve(self, query, conditions, branch, vector):
                return [(f"{branch}-{rank}", 1.0) for rank in range(1, 21)]

        for top_k, kept in ((20, False), (40, True)):
            with self.subTest(top_k=top_k):
                rows, _ = retrieve(Client(), ["水質"], {}, [[1.0]], top_k)
                self.assertEqual(top_k, len(rows))
                self.assertIs(kept, "lexical-17" in {row.id for row in rows})

    def test_late_vector_failure_discards_partial_vector_results(self):
        class Client(BareIndex):
            def embed(self, queries):
                return [[1.0] for _ in queries]

            def retrieve(self, query, conditions, branch, vector):
                if branch == "vector" and query == "later":
                    raise ValueError("private error")
                return [(branch, 1)]

        rows, found, fallback = retrieve_with_embedding(
            Client(), ["first", "later"], {}, 5
        )
        self.assertTrue(fallback)
        self.assertEqual(["lexical"], [row.id for row in rows])
        self.assertEqual([], found["vector"])

    def test_both_empty_produce_empty_results(self):
        class Client(BareIndex):
            def retrieve(self, *args):
                return []

        rows, _ = retrieve(Client(), ["水質"], {}, [[1.0] * 768], 5)
        self.assertEqual(rows, [])
