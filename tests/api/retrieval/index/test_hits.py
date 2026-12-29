"""Validate a native hit against the sealed document and its conditions."""

import copy
from unittest.mock import patch

from depositarai.api.retrieval import index
from depositarai.api.shared.stages import capture_stages
from depositarai.catalog.index_name import catalog_index
from depositarai.conditions import index_fields
from tests.api.retrieval.fixtures.index import BINDING, INDEX, IndexCase
from tests.support.dataset_fixtures import CONDITIONS, IDS, condition_document


class IndexBoundaryTests(IndexCase):
    def test_valid_native_hit_and_unknown_are_retained(self):
        self.assertEqual(self.check_hits(self.response), [(IDS[0], 1.0)])
        self.bundle.condition_metadata[IDS[0]] = condition_document(None, None)
        self.source[index_fields.FIELD] = index_fields.metadata(
            self.bundle.condition_metadata[IDS[0]], "a" * 64
        )
        self.assertEqual(len(self.check_hits(self.response)), 1)

    def test_hit_validation_uses_the_bundle_index_without_scanning_rows(self):
        self.bundle.documents = ()
        self.assertEqual(self.check_hits(self.response), [(IDS[0], 1.0)])

    def test_geographic_hits_fail_if_known_outside_but_keep_unknown(self):
        area = {"place": "near:10002"}
        self.assertEqual(
            [(IDS[0], 1.0)],
            index.validate_hits(
                self.response, self.bundle, INDEX, area, set(), area_ids=set()
            ),
        )
        self.bundle.condition_metadata[IDS[0]]["extent"] = {
            "provenance": "geometry",
            "shape": {"type": "Point", "coordinates": [140, 35]},
        }
        with self.assertRaisesRegex(ValueError, "index hit violates"):
            index.validate_hits(
                self.response, self.bundle, INDEX, area, set(), area_ids=set()
            )

    def test_trace_observes_prefilter_disagreement_without_returning_hit(self):
        self.bundle.condition_metadata[IDS[0]] = condition_document(
            "1995", "1995"
        )
        self.source[index_fields.FIELD] = index_fields.metadata(
            self.bundle.condition_metadata[IDS[0]], "a" * 64
        )
        with capture_stages(True) as trace, self.assertRaises(ValueError):
            self.check_hits(self.response)
        stages = trace.turn_data()
        self.assertEqual({IDS[0]: "outside"}, stages["index_filter"])
        self.assertEqual("index_filter", stages["first_recall_failure"])
        self.assertEqual("failed", stages["status"]["index_filter"])

    def test_partial_results_are_errors_even_with_valid_hits(self):
        for key, value in (
            ("timed_out", True),
            ("timed_out", None),
            ("terminated_early", True),
            ("_shards", {"total": True, "successful": 1, "failed": 0}),
            ("_shards", {"total": 1, "successful": True, "failed": 0}),
            ("_shards", {"total": 1, "successful": 1, "failed": False}),
            ("_shards", {"total": 5, "successful": 5.0, "failed": 0}),
            ("_shards", None),
            ("_shards", {"total": 5, "successful": 5, "failed": 1}),
            ("_shards", {"total": 5, "successful": 4, "failed": 1}),
            ("_shards", {"total": 5, "successful": 4, "failed": 0}),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check_hits({**self.response, key: value})

    def test_error_with_an_empty_list_is_not_a_success(self):
        response = {
            **self.response,
            "error": {"type": "search_phase_execution_exception"},
            "hits": {"hits": [], "total": {"value": 0, "relation": "eq"}},
        }
        with self.assertRaises(ValueError):
            self.check_hits(response)

    def test_ranked_hit_must_use_the_id_that_the_index_filters(self):
        self.response["hits"]["hits"][0]["_id"] = IDS[1]
        with self.assertRaises(ValueError):
            self.check_hits(self.response)

    def test_hit_identity_projection_and_acl_drift_are_rejected(self):
        for field, value in (
            ("url", "https://evil.invalid"),
            ("role", ["admin"]),
            ("depositar_document_sha256", "0" * 64),
            ("resource_context", None),
            (index_fields.FIELD, {}),
        ):
            changed = copy.deepcopy(self.response)
            changed["hits"]["hits"][0]["_source"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check_hits(changed)

    def test_resource_context_must_match_sealed_document(
        self,
    ):
        context = {
            "resource_id": IDS[1],
            "name": "Water measurements",
            "format": "CSV",
            "url": self.doc["url"] + "/resource/" + IDS[1],
            "columns": ["station", "temperature"],
            "excerpt": "",
        }
        self.doc["resource_context"] = [context]
        for value in ([], [{**context, "columns": ["invented"]}], None):
            changed = copy.deepcopy(self.response)
            changed["hits"]["hits"][0]["_source"]["resource_context"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.check_hits(changed)
        changed = copy.deepcopy(self.response)
        del changed["hits"]["hits"][0]["_source"]["resource_context"]
        with self.assertRaises(ValueError):
            self.check_hits(changed)
        self.source["resource_context"] = [copy.deepcopy(context)]
        self.assertEqual(self.check_hits(self.response), [(IDS[0], 1.0)])

    def test_native_query_requests_sealed_resource_context(
        self,
    ):
        client = index.IndexClient.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.binding = BINDING
        client.origin = "https://opensearch-search:9200"
        client.transport = object()
        client.excluded = frozenset()
        with (
            patch.object(index, "read_secret", return_value="fixture"),
            patch.object(
                client, "json_request", return_value=self.response
            ) as send,
        ):
            self.assertEqual(
                client.retrieve("氣候", CONDITIONS, "lexical", None),
                [(IDS[0], 1.0)],
            )
        self.assertIn("resource_context", send.call_args.args[2]["_source"])

    def test_known_outside_fails_instead_of_being_silently_dropped(self):
        self.bundle.condition_metadata[IDS[0]] = condition_document(
            "2000", "2000"
        )
        self.source[index_fields.FIELD] = index_fields.metadata(
            self.bundle.condition_metadata[IDS[0]], "a" * 64
        )
        with self.assertRaises(ValueError):
            self.check_hits(self.response)

    def test_wrong_physical_index_duplicates_and_nonfinite_scores_rejected(
        self,
    ):
        for field, value in (
            ("_index", catalog_index("b" * 64)),
            ("_score", float("nan")),
        ):
            changed = copy.deepcopy(self.response)
            changed["hits"]["hits"][0][field] = value
            with self.assertRaises(ValueError):
                self.check_hits(changed)
        changed = copy.deepcopy(self.response)
        changed["hits"]["hits"] *= 2
        with self.assertRaises(ValueError):
            self.check_hits(changed)
