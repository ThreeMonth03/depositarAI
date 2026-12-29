"""Check completeness and identity in exact and ranked lookups."""

from itertools import product
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval import index
from tests.api.retrieval.fixtures.index import BINDING, IndexCase
from tests.support.dataset_fixtures import IDS


class IndexBoundaryTests(IndexCase):
    def test_ranked_recall_refuses_a_missing_or_short_page(self):
        client = object.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.by_id = self.bundle.by_id
        client.excluded = frozenset()
        client.binding = BINDING
        client.exact_urls = (self.doc["url"],)
        for branch, (count, total) in product(
            ("lexical", "vector", "exact"),
            (
                (0, {"value": 1, "relation": "eq"}),
                (1, {"value": 2, "relation": "eq"}),
                (1, {"value": 0, "relation": "eq"}),
                (0, {"value": 0, "relation": "gte"}),
                (0, {"value": False, "relation": "eq"}),
                (0, None),
            ),
        ):
            hits = self.response["hits"]["hits"][:count]
            response = {
                **self.response,
                "hits": {"hits": hits, "total": total},
            }
            vector = [0.1] * 768 if branch == "vector" else None
            with (
                self.subTest(branch=branch, total=total),
                patch.object(client, "_search", return_value=response),
                self.assertRaises(ValueError),
            ):
                client._recall("water", {}, branch, vector)

    def test_readiness_lookup_checks_the_sealed_dataset_by_id(self):
        client = object.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.binding = BINDING
        client.excluded = frozenset()
        with patch.object(
            client, "_search", return_value=self.response
        ) as search:
            self.assertTrue(client.has_dataset(IDS[0]))
            body = search.call_args.args[0]
            filters = body["query"]["bool"]["filter"]
            self.assertIn({"ids": {"values": [IDS[0]]}}, filters)
            self.assertIn(index.catalog_filter(self.bundle.bundle_id), filters)
            self.assertFalse(client.has_dataset(IDS[1]))
            client.excluded = frozenset([IDS[0]])
            with self.assertRaises(ValueError):
                client.has_dataset(IDS[0])

    def test_exact_recall_must_return_the_named_dataset(self):
        client = object.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.by_id = self.bundle.by_id
        client.excluded = frozenset()
        client.binding = BINDING
        client.exact_urls = (self.doc["url"] + "-other",)
        with (
            patch.object(client, "_search", return_value=self.response),
            self.assertRaises(ValueError),
        ):
            client.exact_recall("water", {})

    def test_exact_recall_refuses_unknown_ids_and_overlong_lists(self):
        client = SimpleNamespace(by_id=self.bundle.by_id, excluded=set())
        with self.assertRaises(ValueError):
            index._exact_urls(client, [IDS[1]])
        with patch.object(index, "MAX_PUBLIC_KEYS", 1):
            self.assertEqual(
                (self.doc["url"],), index._exact_urls(client, [IDS[0]])
            )
            with self.assertRaises(ValueError):
                index._exact_urls(client, IDS[:2])
