"""Fuse the actual pinned Haystack component with an injected live-client
boundary.
"""

import unittest
from search.api.retrieval.pipeline import retrieve


class PipelineTests(unittest.TestCase):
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

        with self.assertRaises(Exception):
            retrieve(Client(), ["水質"], {}, [[1.0] * 768], 5)

    def test_both_empty_produce_empty_results(self):
        class Client:
            def retrieve(self, *args):
                return []

        rows, _ = retrieve(Client(), ["水質"], {}, [[1.0] * 768], 5)
        self.assertEqual(rows, [])
