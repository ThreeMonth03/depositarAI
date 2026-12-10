"""Fuse the actual pinned Haystack component with an injected live-client
boundary.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock, get_ident
import unittest
from unittest.mock import patch
from search.api.shared.backend import (
    BackendFailure,
    BackendTimeout,
    CallDeadline,
)
from search.api.shared.stages import capture_stages
from search.api.retrieval import pipeline
from search.api.retrieval.pipeline import retrieve, retrieve_with_embedding


class PipelineTests(unittest.TestCase):
    def test_trace_keeps_each_form_and_its_actual_fusion_without_extra_calls(
        self,
    ):
        lexical = "00000000-0000-4000-8000-000000000001"
        vector = "00000000-0000-4000-8000-000000000002"
        calls = []

        class Client:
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

        with patch.object(pipeline, "_overlap_slot", Lock()):
            plain, plain_branches = retrieve_with_embedding(
                Client(), ["water", "水質"], {}, 2
            )
            count = len(calls)
            with capture_stages(True) as trace:
                traced, traced_branches = retrieve_with_embedding(
                    Client(), ["water", "水質"], {}, 2
                )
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

    def test_first_failure_returns_before_the_other_branch_drains(self):
        for embedding_error in (True, False):
            with self.subTest(embedding_error=embedding_error):
                self.check_first_failure(embedding_error)

    def check_first_failure(self, embedding_error):
        entered, release = Event(), Event()
        calls = []
        error = (
            BackendFailure("embedding unavailable")
            if embedding_error
            else BackendTimeout("keyword deadline")
        )

        class Client:
            def embed(self, queries):
                calls.append("embed")
                if embedding_error:
                    entered.wait(2)
                    raise error
                entered.set()
                release.wait(2)
                return [[1.0] for _ in queries]

            def retrieve(self, query, conditions, branch, vector):
                calls.append((branch, query))
                if not embedding_error:
                    entered.wait(2)
                    raise error
                entered.set()
                release.wait(2)
                return []

        slot = Lock()
        with (
            patch.object(pipeline, "_overlap_slot", slot),
            ThreadPoolExecutor(max_workers=1) as worker,
        ):
            pending = worker.submit(
                retrieve_with_embedding, Client(), ["first", "later"], {}, 5
            )
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaises(type(error)) as caught:
                    pending.result(timeout=0.5)
                self.assertIs(error, caught.exception)
                self.assertTrue(slot.locked())
            finally:
                release.set()
            self.assertTrue(slot.acquire(timeout=2))
            slot.release()
        self.assertCountEqual(calls, ["embed", ("lexical", "first")])

    def test_keywords_run_while_embedding_is_in_flight(self):
        embedding_started, lexical_started = Event(), Event()
        caller = get_ident()
        calls = []

        class Client:
            def embed(self, queries):
                calls.append(("embed", tuple(queries), get_ident()))
                embedding_started.set()
                if not lexical_started.wait(2):
                    raise AssertionError("keyword search waited for embedding")
                return [[1.0]]

            def retrieve(self, query, conditions, branch, vector):
                if branch == "lexical":
                    if not embedding_started.wait(2):
                        raise AssertionError("embedding was not started")
                    lexical_started.set()
                calls.append((branch, query, get_ident()))
                return [("shared", 1.0)]

        rows, _ = retrieve_with_embedding(Client(), ["水質"], {}, 20)
        self.assertEqual(["shared"], [row.id for row in rows])
        self.assertNotEqual(caller, calls[0][2])
        self.assertEqual(("lexical", "水質"), calls[1][:2])
        self.assertNotEqual(caller, calls[1][2])
        self.assertEqual(("vector", "水質", caller), calls[2])

    def test_embedding_failure_fails_closed_and_releases_overlap_slot(self):
        class Client:
            fail = True
            vectors = []

            def embed(self, queries):
                if self.fail:
                    raise ValueError("embedding failed")
                return [[1.0] for _ in queries]

            def retrieve(self, query, conditions, branch, vector):
                self.vectors.append(vector)
                return [("shared", 1.0)]

        client = Client()
        with capture_stages(True) as trace:
            with self.assertRaisesRegex(ValueError, "embedding failed"):
                retrieve_with_embedding(client, ["水質"], {}, 20)
            stages = trace.turn_data()
        self.assertEqual("vector", stages["first_recall_failure"])
        self.assertEqual("failed", stages["status"]["vector"])
        self.assertNotEqual("failed", stages["status"]["bm25"])
        self.assertTrue(all(vector is None for vector in client.vectors))
        client.fail = False
        rows, _ = retrieve_with_embedding(client, ["水質"], {}, 20)
        self.assertEqual(["shared"], [row.id for row in rows])
        self.assertEqual([None, [1.0]], client.vectors[-2:])

    def test_both_branches_share_deadline_and_stop_later_queries(self):
        embed_started, keyword_started, release = Event(), Event(), Event()
        calls = []
        deadline = CallDeadline(0.5)

        class Client:
            def embed(self, queries):
                calls.append(("embed", pipeline.current_deadline.get()))
                embed_started.set()
                release.wait(2)
                return [[1.0] for _ in queries]

            def retrieve(self, query, conditions, branch, vector):
                calls.append((query, pipeline.current_deadline.get()))
                keyword_started.set()
                release.wait(2)
                return []

        slot = Lock()
        with (
            patch.object(pipeline, "_overlap_slot", slot),
            capture_stages(True) as trace,
        ):
            try:
                with self.assertRaises(BackendTimeout):
                    deadline.run(
                        retrieve_with_embedding,
                        Client(),
                        ["first", "later"],
                        {},
                        5,
                    )
                self.assertTrue(embed_started.is_set())
                self.assertTrue(keyword_started.is_set())
                self.assertTrue(slot.locked())
                stages = trace.turn_data()
                self.assertIsNone(stages["first_recall_failure"])
                self.assertEqual("unmeasured", stages["status"]["bm25"])
                self.assertEqual("unmeasured", stages["status"]["vector"])
            finally:
                release.set()
            self.assertTrue(slot.acquire(timeout=2))
            slot.release()
        self.assertCountEqual(
            calls, [("embed", deadline), ("first", deadline)]
        )

    def test_both_branches_receive_exact_same_conditions_and_fuse(self):
        calls = []

        class Client:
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

        class Client:
            def retrieve(self, query, conditions, branch, vector):
                calls.append((query, branch, vector[0]))
                return [(query + "-" + branch, 1.0)]

        rows, branches = retrieve(
            Client(), ["水質", "water quality"], {}, [[1.0], [2.0]], 20
        )
        self.assertEqual(
            [
                ("水質", "lexical", 1.0),
                ("水質", "vector", 1.0),
                ("water quality", "lexical", 2.0),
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
        class Client:
            def retrieve(self, query, conditions, branch, vector):
                return [(f"{branch}-{rank}", 1.0) for rank in range(1, 21)]

        for top_k, kept in ((20, False), (40, True)):
            with self.subTest(top_k=top_k):
                rows, _ = retrieve(Client(), ["水質"], {}, [[1.0]], top_k)
                self.assertEqual(top_k, len(rows))
                self.assertIs(kept, "lexical-17" in {row.id for row in rows})

    def test_failed_branch_does_not_return_one_sided_results(self):
        class Client:
            def retrieve(self, query, conditions, branch, vector):
                if branch == "vector":
                    raise ValueError("private error")
                return [("found", 1)]

        with self.assertRaisesRegex(ValueError, "private error"):
            retrieve(Client(), ["水質"], {}, [[1.0] * 768], 5)

    def test_both_empty_produce_empty_results(self):
        class Client:
            def retrieve(self, *args):
                return []

        rows, _ = retrieve(Client(), ["水質"], {}, [[1.0] * 768], 5)
        self.assertEqual(rows, [])
