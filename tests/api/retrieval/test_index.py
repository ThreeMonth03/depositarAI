"""Native read boundary without live servers or models."""

import copy
import json
import sys
import tempfile
import unittest
from functools import partial
from itertools import product
from pathlib import Path
from threading import Barrier, Event
from types import MappingProxyType, SimpleNamespace
from unittest.mock import Mock, patch

from depositarai import eligibility
from depositarai.api.retrieval import index, pipeline
from depositarai.api.retrieval.query import retrieval_query
from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.api.shared import backend, backend_contract
from depositarai.api.shared.setup_errors import SetupError
from depositarai.api.shared.stages import capture_stages
from depositarai.catalog import embedding, spatial
from depositarai.catalog.build import builder
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index, scoped_query_user
from depositarai.catalog.metadata import normalize_package
from depositarai.catalog.policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
)
from depositarai.conditions import index_fields
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import classify_parts, validate_conditions
from depositarai.transport.http import HTTPResponse
from tests.support.dataset_fixtures import (
    CONDITIONS,
    IDS,
    condition_document,
    evidence_document,
    formats,
    report,
    resource,
    upload,
)
from tests.support.language_fixture import language_bundle, language_report
from tests.support.recall_fixture import RecordingIndex, retrieve
from tests.support.sealed_catalog_fixture import (
    SealedCatalogFixture,
    _record,
    evaluate,
    index_response,
    indexed_documents,
    search_index,
)

INDEX = catalog_index("a" * 64)
BINDING = {"index": INDEX, "username": scoped_query_user(INDEX)}


class IndexBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.doc = {
            "dataset_id": IDS[0],
            "url": "https://data.depositar.io/dataset/a",
            "role": ["Rdepositar_search"],
            "label": ["catalog"],
            "virtual_host": ["catalog"],
            "resource_context": [],
            "depositar_document_sha256": "c" * 64,
        }
        self.bundle = SimpleNamespace(
            documents=[self.doc],
            by_id={IDS[0]: self.doc},
            bundle_id="a" * 64,
            manifest_sha256="b" * 64,
            condition_metadata={IDS[0]: condition_document("2025", "2025")},
            embedding_identity=None,
        )
        self.source = {
            **self.doc,
            index_fields.FIELD: index_fields.metadata(
                self.bundle.condition_metadata[IDS[0]], "a" * 64
            ),
        }
        self.response = {
            "timed_out": False,
            "_shards": {"total": 5, "successful": 5, "failed": 0},
            "hits": {
                "total": {"value": 1, "relation": "eq"},
                "hits": [
                    {
                        "_id": IDS[0],
                        "_index": INDEX,
                        "_score": 1.0,
                        "_source": self.source,
                    }
                ],
            },
        }

    def check_hits(self, response):
        return index.validate_hits(
            response, self.bundle, INDEX, CONDITIONS, set()
        )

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

    def test_geographic_filter_preserves_unknown_in_both_recall_paths(self):
        clause = index.area_filter("region:東部")
        params = {"area_filter": clause}
        place = {"place": "region:東部"}
        lexical = retrieval_query(
            "測站", place, "a" * 64, branch="lexical", **params
        )
        vector = retrieval_query(
            "測站",
            place,
            "a" * 64,
            branch="vector",
            vector=[1] + [0] * (embedding.DIMENSIONS - 1),
            **params,
        )
        root_filter = lexical["query"]["bool"]["filter"][0]
        native_filter = vector["query"]["bool"]["must"][0]["nested"]["query"][
            "knn"
        ][index_fields.VECTOR_FIELD]["filter"]
        self.assertEqual(root_filter, native_filter)
        area = root_filter["bool"]["filter"][-1]["bool"]
        self.assertEqual(1, area["minimum_should_match"])
        self.assertEqual(
            [clause, {"term": {spatial.PROVENANCE: "unknown"}}], area["should"]
        )

    def test_map_box_uses_worldwide_publisher_shape_intersection(self):
        key = "bbox:139.5000000,35.5000000,140.0000000,36.0000000"
        clause = index.area_filter(key)
        shape = clause["geo_shape"][spatial.FIELD]
        self.assertEqual("intersects", shape["relation"])
        self.assertEqual(
            [
                [
                    [139.5, 35.5],
                    [140, 35.5],
                    [140, 36],
                    [139.5, 36],
                    [139.5, 35.5],
                ]
            ],
            shape["shape"]["coordinates"],
        )
        self.assertEqual("Polygon", shape["shape"]["type"])
        self.assertEqual({"place": key}, validate_conditions({"place": key}))

    def test_map_box_keeps_contact_but_excludes_a_hole(self):
        key = "bbox:139.5000000,35.5000000,140.0000000,36.0000000"
        clause = index.area_filter(key)
        outer = spatial.bbox_shape((138, 34, 142, 38))
        hole = spatial.bbox_shape((139, 35, 141, 37))
        shapes = {
            "station": {"type": "Point", "coordinates": [139.75, 35.75]},
            "line": {
                "type": "LineString",
                "coordinates": [[139.6, 35.6], [139.9, 35.9]],
            },
            "twin": spatial.bbox_shape((139.5, 35.5, 140, 36)),
            "edge": spatial.bbox_shape((140, 35.5, 141, 36)),
            "hole": {
                "type": "Polygon",
                "coordinates": [
                    outer["coordinates"][0],
                    hole["coordinates"][0][::-1],
                ],
            },
        }
        hits = set()
        for identifier, shape in shapes.items():
            extent, invalid = spatial.dataset_extent(shape, [])
            self.assertFalse(invalid)
            if evaluate(clause, {spatial.FIELD: extent["shape"]}):
                hits.add(identifier)
        self.assertEqual(hits, {"station", "line", "twin", "edge"})
        crossing = {
            "type": "LineString",
            "coordinates": [[139, 35.75], [141, 35.75]],
        }
        self.assertTrue(evaluate(clause, {spatial.FIELD: crossing}))

    def test_county_evidence_only_supports_county_selection(self):
        key = IDS[0]
        metadata = {"extent": spatial.UNKNOWN, "inferred_county": "63000"}
        flat = {
            spatial.PROVENANCE: "unknown",
            spatial.INFERRED_COUNTY: "63000",
        }
        cases = (
            ("county:63000", "match", True),
            ("county:65000", "outside", False),
            ("county:63000050", "unknown", False),
            ("near:63000050", "unknown", False),
            ("region:北部", "unknown", False),
        )
        for place, state, match in cases:
            with self.subTest(place=place):
                clause = index.area_filter(place)
                members = index.code_area_members({key: metadata}, place)
                self.assertEqual(match, evaluate(clause, flat))
                self.assertEqual(
                    state, index.place_state(key, metadata, members, place)
                )
                query = retrieval_query(
                    "資料",
                    {"place": place},
                    "a" * 64,
                    branch="lexical",
                    area_filter=clause,
                    area_scope="unknown",
                )
                unknown = query["query"]["bool"]["filter"][0]["bool"][
                    "filter"
                ][-1]
                self.assertEqual(state == "unknown", evaluate(unknown, flat))
        box = "bbox:121.5000000,25.0000000,121.6000000,25.1000000"
        self.assertNotIn(
            spatial.INFERRED_COUNTY, json.dumps(index.area_filter(box))
        )
        self.assertEqual(
            "unknown", index.place_state(key, metadata, set(), box)
        )

    def test_a_row_is_checked_against_each_condition(self):
        row = {
            **evidence_document(resource(upload("a.docx")), start="2020"),
            "extent": {"provenance": "publisher"},
        }
        docx = {"formats": formats(["DOCX"])}
        years = {"time": {"start": "2020", "end": "2020"}}
        place = {"place": "region:北部"}
        for conditions, area, expected in (
            ({}, None, {}),
            (docx, None, {"formats": "match"}),
            (
                {"formats": formats(exclude=["DOCX"])},
                None,
                {"formats": "outside"},
            ),
            (place, {"a"}, {"place": "match"}),
            (place, {"b"}, {"place": "outside"}),
            (
                {**years, **docx, **place},
                {"a"},
                {"place": "match", "time": "match", "formats": "match"},
            ),
        ):
            with self.subTest(conditions=conditions, area=area):
                self.assertEqual(
                    expected, index.condition_parts("a", row, conditions, area)
                )
        for conditions, area in ((place, None), (docx, {"a"})):
            with (
                self.subTest(conditions=conditions, area=area),
                self.assertRaises((KeyError, ValueError)),
            ):
                index.condition_parts("a", row, conditions, area)

    def test_publisher_facets_do_not_project_files_or_dates(self):
        conditions = {"publisher": formats(["Lab"])}
        rows = [
            {**condition_document(), "publisher": [label]}
            for label in ("Lab", "Other", "Lab")
        ]
        with patch.object(
            index, "condition_fields", wraps=condition_fields
        ) as projected:
            parts = [
                index.condition_parts("a", row, conditions, None)
                for row in rows
            ]
        self.assertEqual(
            [part["publisher"] for part in parts],
            ["match", "outside", "match"],
        )
        projected.assert_not_called()

    def test_map_box_rejects_bad_bounds_and_crossing_the_antimeridian(self):
        limit = "bbox:139.0000000,30.0000000,149.0000000,40.0000000"
        self.assertEqual(validate_conditions({"place": limit})["place"], limit)
        values = (
            "179.0000000,-17.0000000,-179.0000000,-16.0000000",
            "-0.0000000,0.0000000,0.0000000,1.0000000",
            "139.0000000,30.0000000,140.0000000,30.0000000",
            "139.0000000,30.0000000,150.0000000,31.0000000",
            "139.0000000,89.0000000,140.0000000,91.0000000",
            "179.0000000,0.0000000,181.0000000,1.0000000",
            "nan,0.0000000,1.0000000,1.0000000",
        )
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_conditions({"place": "bbox:" + value})
        with self.assertRaisesRegex(ValueError, "unknown administrative"):
            validate_conditions({"place": "county:99999"})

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

    def test_an_area_must_include_every_intersection(self):
        client = SimpleNamespace(
            by_id=self.bundle.by_id,
            bundle=self.bundle,
            binding=BINDING,
            _search=Mock(
                return_value={
                    **self.response,
                    "hits": {
                        "hits": [],
                        "total": {"value": 1, "relation": "eq"},
                    },
                }
            ),
        )
        with self.assertRaises(ValueError):
            index.IndexClient.area_members(client, {})

    def test_a_full_area_page_cannot_hide_more_intersections(self):
        client = object.__new__(index.IndexClient)
        client.by_id = self.bundle.by_id
        client.bundle = self.bundle
        client.binding = BINDING
        self.bundle.condition_metadata[IDS[0]]["extent"] = {
            "provenance": "inferred_region",
        }
        hit = {"_id": IDS[0], "_index": INDEX}
        response = {
            **self.response,
            "hits": {"hits": [hit], "total": {"value": 2, "relation": "eq"}},
        }
        with (
            patch.object(client, "_search", return_value=response),
            self.assertRaises(ValueError),
        ):
            client.area_members({})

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

    def test_error_with_an_empty_list_is_not_a_success(self):
        response = {
            **self.response,
            "error": {"type": "search_phase_execution_exception"},
            "hits": {"hits": [], "total": {"value": 0, "relation": "eq"}},
        }
        with self.assertRaises(ValueError):
            self.check_hits(response)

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

    def test_known_outside_fails_instead_of_being_silently_dropped(self):
        self.bundle.condition_metadata[IDS[0]] = condition_document(
            "2000", "2000"
        )
        self.source[index_fields.FIELD] = index_fields.metadata(
            self.bundle.condition_metadata[IDS[0]], "a" * 64
        )
        with self.assertRaises(ValueError):
            self.check_hits(self.response)

    def test_report_binds_query_manifest_conditions_and_backend(self):
        value = report("氣候", conditions=CONDITIONS)
        self.assertEqual(
            len(
                ValidatedSearch.from_report(
                    "氣候",
                    value,
                    conditions=CONDITIONS,
                    manifest_sha256="b" * 64,
                    maximum=20,
                ).rows
            ),
            5,
        )
        for field, replacement in (
            ("conditions", {}),
            ("manifest_sha256", "a" * 64),
            ("ranking", "fess-rrf"),
            ("query_sha256", "0" * 64),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                ValidatedSearch.from_report(
                    "氣候",
                    {**value, field: replacement},
                    conditions=CONDITIONS,
                    manifest_sha256="b" * 64,
                    maximum=20,
                )

    def test_report_count_duplicates_and_provenance_rejected(self):
        value = report("氣候", conditions=CONDITIONS)
        with self.assertRaises(ValueError):
            ValidatedSearch.from_report(
                "氣候",
                value,
                conditions=CONDITIONS,
                manifest_sha256="b" * 64,
                maximum=1,
            )
        for rows in (
            [value["results"][0]] * 2,
            [
                {**row, "searchers": ["default"]}
                for row in report("氣候")["results"]
            ],
            list(reversed(value["results"])),
        ):
            with self.assertRaises(ValueError):
                ValidatedSearch.from_report(
                    "氣候",
                    {**value, "results": rows},
                    conditions=CONDITIONS,
                    manifest_sha256="b" * 64,
                    maximum=20,
                )

    def test_binding_is_bounded_owned_file_not_user_chosen_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "binding"
            value = {
                **BINDING,
                "manifest_sha256": "b" * 64,
                "bundle_id": "a" * 64,
                "projection_schema": index_fields.VERSION,
            }
            path.write_text(json.dumps(value))
            path.chmod(0o600)
            self.assertEqual(index.load_binding(path, self.bundle), value)
            path.write_text(json.dumps(value).ljust(4096))
            self.assertEqual(index.load_binding(path, self.bundle), value)
            path.chmod(0o644)
            with self.assertRaises(SetupError):
                index.load_binding(path, self.bundle)
            path.chmod(0o600)
            for change, message in (
                ({"index": "fess.20260917120000"}, "index: expected"),
                ({"index": "*"}, "index: expected"),
                ({"index": INDEX + "/_bulk"}, "index: expected"),
                ({"username": "depositar_filtered"}, "username: expected"),
                ({"username": None}, "username: expected"),
                ({"bundle_id": "c" * 64}, "bundle_id: expected " + "a" * 64),
                ({"manifest_sha256": "c" * 64}, "manifest_sha256: expected b"),
                ({"projection_schema": 0}, "projection_schema: expected"),
                ({"password": "geheim"}, "expected the keys bundle_id, index"),
            ):
                path.write_text(json.dumps({**value, **change}))
                with self.assertRaisesRegex(
                    SetupError, "^index binding: " + message
                ):
                    index.load_binding(path, self.bundle)
            del value["username"]
            path.write_text(json.dumps(value))
            with self.assertRaisesRegex(SetupError, "expected the keys"):
                index.load_binding(path, self.bundle)
            path.write_text("x" * 4097)
            with self.assertRaises(ValueError):
                index.load_binding(path, self.bundle)

    def test_invalid_alternates_cannot_reach_network(self):
        payload = {
            "query": "air quality",
            "top_k": 5,
            "conditions": {},
            "withdrawn": [],
        }
        with patch.object(index, "IndexClient") as client:
            for alternates in (
                "空氣品質",
                ("water",),
                ["空氣品質"] * 2,
                ["空氣品質", "PM2 5", "AQI", "air pollution"],
                ["PM2.5"],
                ["air quality"],
                [1],
                [""],
                ["空氣\u200b品質"],
            ):
                with (
                    self.subTest(alternates=alternates),
                    self.assertRaises(ValueError),
                ):
                    index.retrieve_from_index(
                        {**payload, "alternates": alternates}, None
                    )
            client.assert_not_called()
        self.assertEqual(
            ["空氣品質", "PM2 5"],
            index.alternate_queries(["空氣品質", "PM2 5"], "air quality"),
        )
        forms = ["空氣品質", "PM2 5", "AQI"]
        self.assertEqual(forms, index.alternate_queries(forms, "air quality"))

    def test_invalid_payload_cannot_reach_network(self):
        with patch.object(index, "IndexClient") as client:
            for payload in (
                {},
                {
                    "query": "氣候",
                    "top_k": True,
                    "conditions": CONDITIONS,
                    "withdrawn": [],
                },
                {
                    "query": "氣候",
                    "top_k": 5,
                    "conditions": {"bbox": [0, 0, 1, 1]},
                    "withdrawn": [],
                },
            ):
                with self.assertRaises(ValueError):
                    index.retrieve_from_index(payload, None)
            client.assert_not_called()

    def test_a_choice_and_a_withdrawal_both_remove_candidates(self):
        self.bundle.ids_by_choice = {"language": {("eng",): [IDS[0]]}}
        payload = {
            "query": "water",
            "top_k": index.MAX_RETRIEVED,
            "conditions": {"language": formats(["zho"])},
            "withdrawn": [IDS[1]],
        }
        with (
            patch.object(index, "sealed_bundle", return_value=self.bundle),
            patch.object(
                index, "IndexClient", side_effect=RuntimeError
            ) as client,
            self.assertRaises(RuntimeError),
        ):
            index.retrieve_from_index(payload, None)
        client.assert_called_once_with(self.bundle, {IDS[0], IDS[1]})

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

    def test_index_transport_builds_the_pinned_opener_once(self):
        context = object()
        with (
            patch.object(index, "load_binding", return_value=BINDING),
            patch.object(index, "service_address"),
            patch.object(
                index.ssl, "create_default_context", return_value=context
            ) as create,
            patch("urllib.request.build_opener") as build,
        ):
            index.IndexClient(self.bundle, ())
        create.assert_called_once_with(cafile="/run/index/root-ca.pem")
        # One opener for the index and one for the embedding transport.
        self.assertEqual(build.call_count, 2)
        self.assertIs(build.call_args_list[0].args[-1]._context, context)

    def test_embedding_identity_cpu_and_no_truncation(self):
        client = index.IndexClient.__new__(index.IndexClient)
        client.embedding_transport = object()
        self.enterContext(
            patch.object(
                index,
                "service_address",
                return_value="http://depositarai.test",
            )
        )
        tags = {
            "models": [
                {"name": embedding.MODEL, "digest": embedding.MODEL_DIGEST}
            ]
        }
        vectors = [[1.0] * 768, [0.5] * 768]
        with patch.object(
            client,
            "json_request",
            side_effect=[
                tags,
                {"model": embedding.MODEL, "embeddings": vectors},
            ],
        ) as send:
            # Embed each distinct prompt once and keep all ranking forms.
            results = client.embed(["水質", "water quality", "  水質 "])
            self.assertEqual([vectors[0], vectors[1], vectors[0]], results)
            self.assertIsNot(results[0], results[2])
            payload = send.call_args.args[2]
            self.assertEqual(
                [
                    "task: search result | query: 水質",
                    "task: search result | query: water quality",
                ],
                payload["input"],
            )
            self.assertIs(payload["truncate"], False)
            self.assertEqual(-1, payload["keep_alive"])
            self.assertEqual(payload["options"]["num_gpu"], 0)
        with patch.object(
            client,
            "json_request",
            side_effect=[
                tags,
                {"model": embedding.MODEL, "embeddings": vectors[:1]},
            ],
        ):
            with self.assertRaises(ValueError):
                client.embed(["水質", "water quality"])
        with patch.object(
            client, "json_request", return_value={"models": []}
        ) as send:
            with self.assertRaises(ValueError):
                client.embed(["水質"])
            self.assertEqual(send.call_count, 1)

    def test_embedding_transport_uses_the_remaining_retrieval_deadline(self):
        client = index.IndexClient.__new__(index.IndexClient)
        self.enterContext(
            patch.object(
                index,
                "service_address",
                return_value="http://depositarai.test",
            )
        )
        clock = [0.0]
        bounds = []

        def send(request, *, timeout, max_bytes):
            bounds.append(timeout)
            self.assertEqual(2 * 1024**2, max_bytes)
            if request.url.endswith("/api/tags"):
                clock[0] += 2.5
                value = {
                    "models": [
                        {
                            "name": embedding.MODEL,
                            "digest": embedding.MODEL_DIGEST,
                        }
                    ]
                }
            else:
                value = {"model": embedding.MODEL, "embeddings": [[1.0] * 768]}
            return SimpleNamespace(
                status=200, url=request.url, body=json.dumps(value).encode()
            )

        client.embedding_transport = SimpleNamespace(send=send)
        with patch.object(
            backend_contract,
            "time",
            SimpleNamespace(monotonic=lambda: clock[0]),
        ):
            deadline = backend_contract.CallDeadline(3)
            self.assertEqual(
                [[1.0] * 768], deadline.run(client.embed, ["水質"])
            )
            self.assertEqual([3, 0.5], bounds)
            bounds.clear()
            with self.assertRaises(backend_contract.BackendTimeout):
                backend_contract.CallDeadline(2).run(client.embed, ["水質"])
            self.assertEqual([2], bounds)

    def test_a_catalog_selection_keeps_the_same_filename_evidence(self):
        from depositarai.api.retrieval.results import catalog_card

        raw = _record(1, "stations")
        raw.update(start_time="2019", end_time="2025")
        raw["resources"][0]["name"] = "stations_2018_2024_2026.csv"
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        bundle = fixture.bundle
        key = raw["id"]
        interval = validate_conditions(
            {"time": {"start": "2026", "end": "2026"}}
        )["time"]
        card = catalog_card(
            bundle.by_id[key],
            bundle.condition_metadata[key],
            1,
            display=bundle.display.get(key),
            interval=interval,
        )
        self.assertEqual([2026], card["presentation"]["filename_years"])

    def test_only_requested_file_years_outside_coverage_reach_the_card(self):
        raw = _record(1, "stations")
        raw.update(start_time="2019", end_time="2025")
        raw["resources"][0]["name"] = "stations_2018_2024_2026.csv"
        raw["resources"][0]["url"] = "https://example.test/stations.csv"
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        settings = index.Settings(
            "development", fixture.manifest_sha256, fixture.path, Path("key")
        )
        identifier = raw["id"]
        metadata = fixture.bundle.condition_metadata[identifier]
        hit = SimpleNamespace(id=identifier, score=1.0)
        keys = set()
        with (
            patch.object(
                index,
                "IndexClient",
                return_value=Mock(by_id=fixture.bundle.by_id),
            ),
            patch.object(
                pipeline,
                "retrieve_with_embedding",
                return_value=([hit], {"lexical": [identifier]}, False),
            ),
        ):
            for year, state, years in (
                ("2026", "unknown", [2026]),
                ("2024", "match", None),
                ("2018", "unknown", [2018]),
            ):
                conditions = {"time": {"start": year, "end": year}}
                parts = index.condition_parts(
                    identifier, metadata, conditions, None
                )
                self.assertEqual(state, parts["time"])
                result = index.retrieve_from_index(
                    {
                        "query": "測站",
                        "top_k": 1,
                        "conditions": conditions,
                        "withdrawn": [],
                    },
                    settings,
                )
                card = ValidatedSearch.from_report(
                    "測站",
                    result,
                    conditions=conditions,
                    manifest_sha256=fixture.manifest_sha256,
                    maximum=1,
                ).cards()[0]
                self.assertEqual("2025", card["temporal_coverage"]["end"])
                self.assertEqual(
                    years, card["presentation"].get("filename_years")
                )
                keys.add(card["presentation"]["duplicate_key"])
        self.assertEqual(1, len(keys))

    def test_cards_use_sealed_coverage_without_index_or_query_date_inference(
        self,
    ):
        # Declared dates win even over a title naming a period; a title
        # period stands in only when no date is declared.
        coverage = (
            ("2020", "2025", "2030 年氣候資料", "complete"),
            ("2024-2", "2024-02-29", "2030 年氣候資料", "complete"),
            ("2024", None, "114年5月氣候資料", "partial"),
            (None, None, "氣候資料", "absent"),
            ("2024-02-30", "2024", "2030 年氣候資料", "invalid"),
        )
        titled = (
            ("鳥類監測-114年5月", ("2025-05", "2025-05")),
            ("(108~109年度)氣候資料", ("2019", "2020")),
        )
        dated = [(start, end, title) for start, end, title, _ in coverage]
        dated += [(None, None, title) for title, _ in titled]
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        source = base / "datasets.jsonl"
        records = [
            {
                "id": IDS[number],
                "name": f"coverage-{number}",
                "private": False,
                "state": "active",
                "type": "dataset",
                "title": title,
                "start_time": start,
                "end_time": end,
                "created_time": "2010",
                "metadata_created": "2026-01-01T00:00:00",
                "metadata_modified": "2026-01-02T00:00:00",
            }
            for number, (start, end, title) in enumerate(dated)
        ]
        source.write_text(
            "".join(json.dumps(record) + "\n" for record in records)
        )
        source.chmod(0o600)
        output = base / "bundles"
        output.mkdir(mode=0o700)
        built = builder.build_bundle(source, output)
        bundle_path = Path(built["bundle_path"])
        for artifact in bundle_path.iterdir():
            self.addCleanup(artifact.chmod, 0o600)
        self.addCleanup(bundle_path.chmod, 0o700)
        bundle = CatalogBundle.load(
            bundle_path, expected_manifest_sha256=built["manifest_sha256"]
        )
        by_id = {row["dataset_id"]: row for row in bundle.documents}
        self.assertTrue(
            all("temporal_coverage" not in row for row in by_id.values())
        )
        fused = [
            SimpleNamespace(id=identifier, score=1 / rank)
            for rank, identifier in enumerate(by_id, 1)
        ]
        branches = {name: set(by_id) for name in ("lexical", "vector")}
        pipeline = SimpleNamespace(
            retrieve_with_embedding=lambda *_args, **kwargs: (
                fused,
                branches,
                True,
            )
        )
        client = SimpleNamespace(by_id=by_id)
        with (
            patch.object(index, "IndexClient", return_value=client),
            patch.dict(
                sys.modules, {"depositarai.api.retrieval.pipeline": pipeline}
            ),
        ):
            result = index.retrieve_from_index(
                {
                    "query": "找 2040 年氣候",
                    "top_k": len(records),
                    "conditions": {},
                    "withdrawn": [],
                },
                SimpleNamespace(
                    bundle_path=bundle_path,
                    manifest_sha256=built["manifest_sha256"],
                ),
            )
        self.assertIs(result["vector_fallback"], True)
        cards = ValidatedSearch.from_report(
            "找 2040 年氣候",
            result,
            conditions={},
            manifest_sha256=built["manifest_sha256"],
            maximum=len(records),
        ).cards()
        expected = [
            {
                "start": start,
                "end": end,
                "status": status,
                "source": "metadata",
            }
            for start, end, _, status in coverage
        ] + [
            {
                "start": start,
                "end": end,
                "status": "complete",
                "source": "title",
            }
            for _, (start, end) in titled
        ]
        by_card = {card["dataset_id"]: card for card in cards}
        for number, coverage_shown in enumerate(expected):
            card = by_card[IDS[number]]
            self.assertEqual(card["temporal_coverage"], coverage_shown)
            self.assertEqual(card["metadata_modified"], "2026-01-02T00:00:00")


class WithdrawnRecallTests(unittest.TestCase):
    """Both recall branches exclude withdrawn datasets in the index query.

    A stand-in OpenSearch applies each request's own filters to forty
    ranked documents and returns the best ``size`` that pass, as an
    efficient kNN filter and the outer filter do.
    """

    def setUp(self):
        self.build_index(40)

    def build_index(self, size):
        documents, metadata = [], {}
        for number in range(1, size + 1):
            identifier = f"00000000-0000-4000-8000-{number:012d}"
            url = f"https://data.depositar.io/dataset/ranked-{number}"
            documents.append(
                {
                    "dataset_id": identifier,
                    "url": url,
                    "role": [CATALOG_SEARCH_ROLE],
                    "label": [CATALOG_LABEL],
                    "virtual_host": [CATALOG_VIRTUAL_HOST],
                    "resource_context": [],
                    "depositar_document_sha256": "c" * 64,
                }
            )
            metadata[identifier] = condition_document("2025", "2025")
        self.bundle = SimpleNamespace(
            documents=documents,
            by_id={row["dataset_id"]: row for row in documents},
            bundle_id="a" * 64,
            manifest_sha256="b" * 64,
            condition_metadata=metadata,
        )
        self.indexed = list(indexed_documents(self.bundle))
        self.ids = [row["dataset_id"] for row in documents]

    def opensearch(self, _transport, _url, body, *, authorization):
        index_name = _url.split("/")[-2] if _url else INDEX
        return search_index(body, self.indexed, index_name)

    response = staticmethod(partial(index_response, index_name=INDEX))

    def client(self, withdrawn):
        client = index.IndexClient.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.binding = BINDING
        client.origin = "https://opensearch-search:9200"
        client.transport = object()
        client.excluded = frozenset(withdrawn)
        client.by_id = {
            row["dataset_id"]: row for row in self.bundle.documents
        }
        return client

    def recall(self, client, branch, conditions=None):
        vector = [0.1] * 768 if branch == "vector" else None
        area = {"place": "region:北部"} if client.area_ids is not None else {}
        with (
            patch.object(index, "read_secret", return_value="fixture"),
            patch.object(client, "json_request", side_effect=self.opensearch),
        ):
            hits = client.retrieve("氣候", conditions or area, branch, vector)
        return [identifier for identifier, _ in hits]

    def give_metadata(self, position, date, file):
        meta = condition_document(date, date, formats=[file])
        self.bundle.condition_metadata[self.ids[position]] = meta
        fields = index_fields.metadata(meta, self.bundle.bundle_id)
        flat, source = self.indexed[position]
        source[index_fields.FIELD] = fields
        flat.update(
            {f"{index_fields.FIELD}.{k}": v for k, v in fields.items()}
        )

    def test_both_branches_keep_a_title_but_still_check_format(self):
        self.build_index(6)
        rows = self.bundle.condition_metadata
        rows[self.ids[0]] = condition_document(title=("2019", "2022"))
        rows[self.ids[1]] = condition_document("2019", "2020")
        rows[self.ids[2]] = condition_document(
            title=("2026", "2026"), formats=["PDF"]
        )
        rows[self.ids[3]] = condition_document(
            "2019", "2020", title=("2025", "2025")
        )
        rows[self.ids[4]] = condition_document(title=("2019", "2021"))
        rows[self.ids[5]] = condition_document(
            title=("2027", "2027"), file_years=[2025]
        )
        self.indexed = list(indexed_documents(self.bundle))
        client = self.client(())
        with patch.object(index, "sealed_bundle", return_value=self.bundle):
            client.title_periods = index._title_periods(Mock())
        for branch in ("lexical", "vector"):
            with self.subTest(branch=branch):
                self.assertEqual(
                    self.recall(client, branch, CONDITIONS),
                    [self.ids[0], self.ids[2], self.ids[5]],
                )
                both = {**CONDITIONS, "formats": formats(["CSV"])}
                self.assertEqual(
                    self.recall(client, branch, both),
                    [self.ids[0], self.ids[5]],
                )

    def test_filters_run_before_the_hundred_nearest_neighbours(self):
        self.build_index(101)
        year = CONDITIONS
        both = {**year, "formats": formats(["CSV"])}
        for conditions, unknown, withdrawn in (
            (year, False, False),
            (year, True, False),
            (year, False, True),
            (both, False, False),
        ):
            # With two conditions, each earlier dataset meets only one.
            pdf = "2025" if conditions == both else "2020"
            for i in range(0, 100, 2):
                self.give_metadata(i, "2020", "CSV")
                self.give_metadata(i + 1, pdf, "PDF")
            excluded = ()
            if withdrawn:
                excluded = self.ids[:1]
                self.give_metadata(0, "2025", "CSV")
            self.give_metadata(100, None if unknown else "2025", "CSV")
            for branch in ("lexical", "vector"):
                with self.subTest(conditions=conditions, branch=branch):
                    self.assertEqual(
                        self.ids[-1:],
                        self.recall(self.client(excluded), branch, conditions),
                    )

    def test_withdrawn_top_documents_leave_every_slot_to_eligible_ones(self):
        # The twenty best-ranked documents fill a whole request.
        for count, branch in product((5, 20, 35), ("lexical", "vector")):
            client = self.client(self.ids[:count])
            with self.subTest(count=count, branch=branch):
                self.assertEqual(
                    self.ids[count:][:20], self.recall(client, branch)
                )

    def test_a_small_exclusion_does_not_enumerate_the_catalog(self):
        client = self.client([self.ids[0], "absent"])

        class Documents(dict):
            def keys(self):
                raise AssertionError("full catalog scan")

        client.by_id = Documents(client.by_id)
        self.assertEqual(
            client.dataset_filter,
            {"bool": {"must_not": [{"ids": {"values": self.ids[:1]}}]}},
        )

    def test_the_index_gets_the_shorter_list_of_datasets(self):
        for count, sent in ((0, None), (5, 5), (35, 5), (40, 0)):
            client = self.client(self.ids[:count])
            text = json.dumps(client.dataset_filter)
            with self.subTest(count=count):
                self.assertEqual(sent or 0, text.count("00000000-0000"))
                self.assertEqual(count == 5, "must_not" in text)

    def area_client(self, unknown, inside):
        self.indexed = self.indexed[: unknown + inside]
        for flat, _ in self.indexed[:unknown]:
            flat[spatial.PROVENANCE] = "unknown"
        members = self.ids[unknown : unknown + inside]
        for (flat, _), member in zip(
            self.indexed[unknown:], members, strict=True
        ):
            flat[spatial.TOWNSHIPS] = ["65000100"]
            flat[spatial.PROVENANCE] = "inferred_region"
            self.bundle.condition_metadata[member]["extent"] = {
                "provenance": "inferred_region",
                "codes": ("65000100",),
            }
        client = self.client(())
        client.area_ids = set(members)
        client.area_filter = index.area_filter("region:北部")
        return client

    def test_both_branches_recall_partial_districts_with_unknown_places(self):
        client = self.area_client(unknown=0, inside=3)
        for (flat, _), key, code in zip(
            self.indexed,
            self.ids[:3],
            ("63000020", "63000050", "67000320"),
            strict=True,
        ):
            flat[spatial.TOWNSHIPS] = [code]
            self.bundle.condition_metadata[key]["extent"]["codes"] = (code,)
        client.area_ids = frozenset()
        places = (
            "bbox:121.5640000,25.0330000,121.5650000,25.0340000",
            "bbox:121.5750000,25.0280000,121.5760000,25.0290000",
            "radius:121.5645000,25.0335000,0.100000",
        )
        with patch.object(client, "_search", side_effect=self.search_response):
            for place, branch in product(places, ("lexical", "vector")):
                client.map_area = place.startswith("bbox:")
                client.area_filter = index.area_filter(place)
                vector = [0.1] * 768 if branch == "vector" else None
                hits = client.retrieve(
                    "水質", {"place": place}, branch, vector
                )
                self.assertEqual([self.ids[0]], [key for key, _ in hits])

    def test_whole_town_takes_priority_over_partial_town(self):
        client = self.area_client(unknown=0, inside=1)
        place = "bbox:121.5500000,25.0000000,121.6000000,25.0500000"
        client.area_filter = index.area_filter(place)
        client.map_area = True
        codes = ("63000020", "63000010")
        self.indexed[0][0][spatial.TOWNSHIPS] = list(codes)
        self.bundle.condition_metadata[self.ids[0]]["extent"]["codes"] = codes
        with patch.object(client, "_search", side_effect=self.search_response):
            for branch in ("lexical", "vector"):
                vector = [0.1] * 768 if branch == "vector" else None
                hits = client.retrieve(
                    "水質", {"place": place}, branch, vector
                )
                self.assertEqual([self.ids[0]], [key for key, _ in hits])

    def test_both_branches_recall_a_match_behind_twenty_unknown_hits(self):
        client = self.area_client(unknown=20, inside=1)
        for branch in ("lexical", "vector"):
            with self.subTest(branch=branch):
                self.assertEqual(self.ids[:21], self.recall(client, branch))

    def test_fusion_reserves_area_matches_at_small_limits(self):
        client = self.area_client(unknown=20, inside=10)
        for inside in (1, 10):
            with (
                patch.object(self, "indexed", self.indexed[: 20 + inside]),
                patch.object(
                    client, "_search", side_effect=self.search_response
                ),
            ):
                for limit, reserve in (
                    (1, 1),
                    (5, 2),
                    (10, 3),
                    (20, 5),
                    (40, 10),
                ):
                    fused, _ = retrieve(
                        client,
                        ["降雨"],
                        {"place": "region:北部"},
                        [[0.1] * 768],
                        limit,
                    )
                    kept = min(inside, reserve)
                    with self.subTest(inside=inside, limit=limit):
                        self.assertEqual(
                            self.ids[: min(limit - kept, 20)]
                            + self.ids[20 : 20 + kept],
                            [hit.id for hit in fused],
                        )

    def test_fusion_keeps_the_unknown_hit_ahead_of_twenty_in_area_hits(self):
        client = self.area_client(unknown=1, inside=20)
        with patch.object(client, "_search", side_effect=self.search_response):
            for limit in (5, 10, 20, 40):
                with self.subTest(limit=limit):
                    fused, branches = retrieve(
                        client,
                        ["降雨"],
                        {"place": "region:北部"},
                        [[0.1] * 768],
                        limit,
                    )
                    self.assertEqual(
                        self.ids[: min(limit, 21)], [hit.id for hit in fused]
                    )
                    self.assertEqual(self.ids[:21], branches["lexical"])
                    self.assertEqual(self.ids[:21], branches["vector"])

    def test_map_recall_keeps_unknown_and_inside_hits_separately(self):
        client = self.area_client(unknown=2, inside=20)
        client.map_area = True
        for branch in ("lexical", "vector"):
            with self.subTest(branch=branch):
                self.assertEqual(self.ids[:12], self.recall(client, branch))

    def test_a_two_card_map_keeps_one_unknown_when_branches_disagree(self):
        client = self.area_client(unknown=2, inside=2)
        client.map_area = True

        def search(body):
            response = self.search_response(body)
            hits = response["hits"]["hits"]
            if hits[0]["_source"]["dataset_id"] in client.area_ids:
                return response
            # Each branch finds a different unlocated dataset. Both see
            # the same two in the box, so fusion favours those two.
            vector = "nested" in body["query"]["bool"]["must"][0]
            return self.response([hits[int(vector)]["_source"]])

        with patch.object(client, "_search", side_effect=search):
            box = "bbox:120.0000000,23.0000000,121.0000000,24.0000000"
            fused, _ = retrieve(
                client,
                ["降雨"],
                {"place": box},
                [[0.1] * 768],
                2,
            )
        self.assertEqual([hit.id for hit in fused], [self.ids[2], self.ids[0]])

    def test_supplemental_failure_keeps_all_twenty_primary_area_hits(self):
        client = self.area_client(unknown=0, inside=20)
        started = Event()

        def search(body):
            filters = body["query"]["bool"]["filter"][0]["bool"]["filter"]
            if client.area_filter in filters:
                started.set()
                raise failure
            self.assertTrue(started.wait(2))
            return self.search_response(body)

        for failure in (TimeoutError("supplemental recall"), OSError("index")):
            started.clear()
            with (
                self.subTest(error=type(failure).__name__),
                capture_stages(True) as trace,
                patch.object(client, "_search", side_effect=search) as mock,
            ):
                hits = client.retrieve(
                    "降雨", {"place": "region:北部"}, "lexical", None
                )
                self.assertEqual(self.ids[:20], [key for key, _ in hits])
                self.assertEqual(2, mock.call_count)
                self.assertEqual(
                    1, trace.turn_data()["supplemental_recall_failures"]
                )

    def search_response(self, body):
        return self.opensearch(None, None, body, authorization="fixture")

    def test_four_slow_query_forms_fit_the_retrieval_deadline(self):
        # Each primary request must overlap its in-area request. A serial
        # pair cannot reach the rendezvous, even on a fast machine.
        pair = Barrier(2, timeout=3)
        queries = ["rain", "rainfall", "降雨", "雨量"]
        vectors = [[0.1] * 768] * len(queries)
        for client, conditions, expected_calls in (
            (self.client(()), {}, 8),
            (
                self.area_client(unknown=20, inside=1),
                {"place": "region:北部"},
                16,
            ),
        ):
            deadline = backend_contract.CallDeadline(
                backend.RETRIEVAL_TIMEOUT_S
            )

            def search(body):
                self.assertIs(
                    backend_contract.current_deadline.get(), deadline
                )
                if conditions:
                    pair.wait()
                return self.search_response(body)

            with patch.object(client, "_search", side_effect=search) as mock:
                fused, branches = deadline.run(
                    retrieve, client, queries, conditions, vectors, 40
                )
            self.assertEqual(expected_calls, mock.call_count)
            self.assertEqual({"lexical", "vector"}, branches.keys())
            if conditions:
                self.assertIn(self.ids[20], [hit.id for hit in fused])

    def test_optional_recall_cannot_consume_primary_deadline(self):
        client = self.area_client(unknown=1, inside=1)
        pending = Mock()
        pending.result.side_effect = TimeoutError
        clock = SimpleNamespace(monotonic=lambda: 100)
        with (
            patch.object(backend_contract, "time", clock),
            patch.object(
                index._area_recall_workers, "submit", return_value=pending
            ),
            patch.object(client, "_recall", return_value=[(self.ids[0], 2.0)]),
        ):
            fused, branches = backend_contract.CallDeadline(0.25).run(
                retrieve,
                client,
                ["rain"],
                {"place": "region:北部"},
                [[0.1] * 768],
                2,
            )
        self.assertEqual(
            [0.125, 0.125],
            [wait.kwargs["timeout"] for wait in pending.result.call_args_list],
        )
        self.assertIn(self.ids[0], [hit.id for hit in fused])
        self.assertEqual([self.ids[0]], branches["vector"])

    def test_valid_vector_request_fits_with_area_and_withdrawals(self):
        urls = []
        for number in range(3530):
            package = {
                "id": f"00000000-0000-4000-8000-{number:012d}",
                "name": f"{number:04d}" + "a" * 252,
                "title": "Fixture",
                "private": False,
                "state": "active",
                "type": "dataset",
                "resources": [],
            }
            _, url, _ = normalize_package(package, {})
            urls.append(url)
        identifiers = [
            f"00000000-0000-4000-8000-{number:012d}"
            for number in range(len(urls))
        ]
        self.bundle.documents = [
            {"dataset_id": identifier, "url": url}
            for identifier, url in zip(identifiers, urls, strict=True)
        ]
        self.bundle.by_id = {
            row["dataset_id"]: row for row in self.bundle.documents
        }
        # A longer list is never sent: the search then names the rest.
        excluded = identifiers[: len(identifiers) // 2]
        client = self.client(excluded)
        origin = "https://index.example.test/_search"
        transport = Mock()
        transport.send.return_value = HTTPResponse(
            200, (), json.dumps(self.response([])).encode(), origin
        )

        def search(body):
            return embedding.json_request(transport, origin, body, timeout=1)

        key = "radius:121.5000000,25.0500000,50.000000"
        vector = [0.00123456789] * 768
        with patch.object(client, "_search", side_effect=search) as request:
            self.assertEqual([], client.retrieve("rain", {}, "vector", vector))
            client.area_filter = index.area_filter(key)
            self.assertEqual(
                [],
                client.retrieve("rain", {"place": key}, "vector", vector),
            )
        outer = request.call_args.args[0]["query"]["bool"]
        expected = {"bool": {"must_not": [{"ids": {"values": excluded}}]}}
        knn = outer["must"][0]["nested"]["query"]["knn"]
        inner = knn[index_fields.VECTOR_FIELD]["filter"]["bool"]
        self.assertEqual(expected, inner["filter"][-1])

    def test_ids_outside_the_bundle_change_nothing(self):
        stranger = "00000000-0000-4000-8000-999999999999"
        for withdrawn in ((), (stranger,)):
            with self.subTest(withdrawn=withdrawn):
                self.assertEqual(
                    self.ids[:20],
                    self.recall(self.client(withdrawn), "lexical"),
                )

    def test_a_withdrawn_hit_fails_instead_of_being_dropped(self):
        response = self.response([source for _, source in self.indexed[:3]])
        with self.assertRaises(ValueError):
            index.validate_hits(
                response, self.bundle, INDEX, {}, frozenset(self.ids[1:2])
            )
        self.assertEqual(
            self.ids[:3],
            [
                identifier
                for identifier, _ in index.validate_hits(
                    response, self.bundle, INDEX, {}, frozenset()
                )
            ],
        )

    def test_a_full_withdrawal_list_fits_one_worker_request(self):
        withdrawn = [
            f"00000000-0000-4000-8000-{n:012d}"
            for n in range(eligibility.MAX_DATASETS)
        ]
        encoded = backend._bounded(
            {
                "query": "氣候",
                "top_k": 20,
                "conditions": {},
                "withdrawn": withdrawn,
            }
        )
        self.assertLess(len(encoded), backend.MAX_WORKER_BYTES)
        self.assertEqual(
            eligibility.MAX_DATASETS, len(index.withdrawn_ids(withdrawn))
        )

    def test_search_passes_valid_withdrawn_ids_to_the_index_client(self):
        payload = {
            "query": "氣候",
            "top_k": 5,
            "conditions": {},
            "withdrawn": [self.ids[1], self.ids[0]],
        }
        settings = SimpleNamespace(
            bundle_path=Path("/catalog"), manifest_sha256="b" * 64
        )
        with (
            patch.object(index, "sealed_bundle", return_value=self.bundle),
            patch.object(
                index, "IndexClient", side_effect=RuntimeError
            ) as client,
        ):
            with self.assertRaises(RuntimeError):
                index.retrieve_from_index(payload, settings)
            client.assert_called_once_with(
                self.bundle, frozenset(self.ids[:2])
            )
            client.reset_mock()
            for withdrawn in (
                None,
                (self.ids[0],),
                [self.ids[0]] * 2,
                [self.ids[0][:-1] + "A"],
                [1],
                ["00000000-0000-4000-8000-%012d" % n for n in range(10001)],
            ):
                with (
                    self.subTest(withdrawn=str(withdrawn)[:60]),
                    self.assertRaises(ValueError),
                ):
                    index.retrieve_from_index(
                        {**payload, "withdrawn": withdrawn}, settings
                    )
            with self.assertRaises(ValueError):
                index.retrieve_from_index(
                    {k: v for k, v in payload.items() if k != "withdrawn"},
                    settings,
                )
            client.assert_not_called()


class LanguageIndexTests(unittest.TestCase):
    def test_cards_keep_published_and_inferred_language_separate(self):
        built = language_bundle()
        self.addCleanup(built.close)
        payload = {
            "query": "水質資料",
            "top_k": 8,
            "conditions": {},
            "withdrawn": [],
        }
        found = ValidatedSearch.from_report(
            payload["query"],
            language_report(built, payload),
            conditions={},
            manifest_sha256=built.manifest_sha256,
            maximum=8,
        )
        self.assertEqual(
            [
                (None, "zho"),
                (["zho"], None),
                (["eng", "nld"], None),
                (None, None),
                (None, "eng"),
                (None, None),
                (None, None),
                (None, None),
            ],
            [
                (card.get("language"), card.get("inferred_language"))
                for card in found.cards()
            ],
        )

    def test_built_language_projection_and_api_cards(self):
        built = language_bundle()
        self.addCleanup(built.close)
        rows = built.bundle.condition_metadata
        chinese, declared, override, unknown, english, *mixed = rows
        self.assertEqual(
            ["zho", None, None, None, "eng", None, None, None],
            [row.get("inferred_language") for row in rows.values()],
        )
        self.assertEqual(
            {"zho", "eng", "nld"}, built.bundle.condition_values["language"]
        )
        for key, expected in (
            (declared, b'["zho"]'),
            (override, b'["eng","nld"]'),
        ):
            projected = index_fields.metadata(
                rows[key], built.bundle.bundle_id
            )
            self.assertEqual(
                expected,
                json.dumps(
                    projected["language"], separators=(",", ":")
                ).encode(),
            )
            self.assertIsNone(projected["inferred_language"])
        self.assertEqual([], condition_fields(rows[chinese])["language"])

        conditions = {"language": formats(["zho"], exclude=["nld"])}
        payload = {
            "query": "水質資料",
            "top_k": 8,
            "conditions": conditions,
            "withdrawn": [],
        }
        value = language_report(built, payload)
        found = ValidatedSearch.from_report(
            payload["query"],
            value,
            conditions=conditions,
            manifest_sha256=built.manifest_sha256,
            maximum=8,
        )
        self.assertEqual(
            [chinese, declared, unknown, *mixed],
            [row["dataset_id"] for row in found.rows],
        )
        for i, row in enumerate(found.cards()):
            parts = classify_parts(
                condition_fields(rows[row["dataset_id"]]), conditions
            )
            state = "match" if i < 2 else "unknown"
            self.assertEqual({"language": state}, parts)
            self.assertEqual(
                "zho" if i == 0 else None, row.get("inferred_language")
            )

        payload["conditions"] = {"language": formats(exclude=["zho"])}
        rows = language_report(built, payload)["results"]
        self.assertEqual(
            [override, unknown, english, *mixed],
            [row["dataset_id"] for row in rows],
        )


class IndexPipelineTests(unittest.TestCase):
    def test_the_worker_refuses_a_reply_for_a_different_catalog(self):
        settings = SimpleNamespace(manifest_sha256="b" * 64)
        bundle = SimpleNamespace(
            manifest_sha256="a" * 64, condition_metadata={}
        )
        with (
            patch.object(index, "sealed_bundle", return_value=bundle),
            patch.object(index, "IndexClient"),
            patch.object(
                pipeline,
                "retrieve_with_embedding",
                return_value=([], {}, False),
            ),
            self.assertRaises(ValueError),
        ):
            index.retrieve_from_index(
                {
                    "query": "water",
                    "top_k": 1,
                    "conditions": {},
                    "withdrawn": [],
                },
                settings,
            )

    def test_empty_time_format_and_combined_searches_use_the_same_pipeline(
        self,
    ):
        row = report("氣候", count=1)["results"][0]
        context = {
            "resource_id": IDS[1],
            "name": "Observations",
            "format": "CSV",
            "url": row["url"] + "/resource/" + IDS[1],
            "columns": ["temperature", "precipitation"],
            "excerpt": "",
        }
        row["resource_context"] = (
            MappingProxyType(
                {**context, "columns": tuple(context["columns"])}
            ),
        )
        for field in ("tags", "groups", "resource_formats"):
            row[field] = tuple(row[field])
        row = MappingProxyType(row)
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64,
            condition_metadata={
                row["dataset_id"]: condition_document("2020", "2025")
            },
        )
        for conditions in (
            {},
            CONDITIONS,
            {"formats": formats(["CSV"])},
            {**CONDITIONS, "formats": formats(["CSV"], exclude=["ZIP"])},
        ):
            client = RecordingIndex(
                [row], lambda query, branch: [row["dataset_id"]]
            )

            with (
                self.subTest(conditions=conditions),
                patch.object(index, "sealed_bundle", return_value=bundle),
                patch.object(
                    index, "catalog_display_metadata", return_value={}
                ),
                patch.object(index, "IndexClient", return_value=client),
            ):
                result = index.retrieve_from_index(
                    {
                        "query": "氣候",
                        "top_k": 1,
                        "conditions": conditions,
                        "withdrawn": [],
                    },
                    index.Settings(
                        "development", "b" * 64, Path("/catalog"), Path("key")
                    ),
                )
                found = ValidatedSearch.from_report(
                    "氣候",
                    result,
                    conditions=conditions,
                    manifest_sha256="b" * 64,
                    maximum=1,
                )
                self.assertEqual(
                    [row["dataset_id"]], [r["dataset_id"] for r in found.rows]
                )
                self.assertCountEqual(
                    [
                        ("embed", ("氣候",)),
                        ("lexical", "氣候", conditions),
                        ("vector", "氣候", conditions, 0.0),
                    ],
                    client.calls,
                )
                self.assertEqual(
                    ["opensearch-bm25", "opensearch-knn"],
                    found.rows[0]["searchers"],
                )
                self.assertEqual(
                    found.cards()[0]["resource_context"], [context]
                )
                observed = result["results"][0]
                for field in ("tags", "groups", "resource_formats"):
                    self.assertIs(type(observed[field]), list)
                    self.assertEqual(observed[field], list(row[field]))
                    observed[field].append("changed after retrieval")
                    self.assertEqual(tuple(observed[field][:-1]), row[field])
                observed["resource_context"][0]["columns"].clear()
                self.assertEqual(
                    row["resource_context"][0]["columns"],
                    tuple(context["columns"]),
                )
                self.assertEqual(
                    found.cards()[0]["resource_context"], [context]
                )

    def test_alternates_search_both_branches_and_add_their_hits(self):
        # The Chinese row is found only by the Chinese form's keywords.
        rows = report("air quality", count=2)["results"]
        rows[1].update(title="空氣品質監測", notes="測站逐時空氣品質。")
        for value in rows:
            value["resource_context"] = ()
        by_id = {
            value["dataset_id"]: MappingProxyType(value) for value in rows
        }
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64,
            condition_metadata={key: condition_document() for key in by_id},
        )

        def hits(query, branch):
            if query == "空氣品質":
                return [rows[1]["dataset_id"]] if branch == "lexical" else []
            return [rows[0]["dataset_id"]]

        client = RecordingIndex(rows, hits)
        with (
            patch.object(index, "sealed_bundle", return_value=bundle),
            patch.object(index, "catalog_display_metadata", return_value={}),
            patch.object(index, "IndexClient", return_value=client),
        ):
            result = index.retrieve_from_index(
                {
                    "query": "air☀️quality",
                    "top_k": 20,
                    "conditions": {},
                    "withdrawn": [],
                    "alternates": ["空氣品質"],
                },
                SimpleNamespace(
                    bundle_path=Path("/catalog"), manifest_sha256="b" * 64
                ),
            )
        self.assertCountEqual(
            [
                ("embed", ("air quality", "空氣品質")),
                ("lexical", "air quality", {}),
                ("vector", "air quality", {}, 0.0),
                ("lexical", "空氣品質", {}),
                ("vector", "空氣品質", {}, 1.0),
            ],
            client.calls,
        )
        # The envelope still identifies the user's own query.
        found = ValidatedSearch.from_report(
            "air quality",
            result,
            conditions={},
            manifest_sha256="b" * 64,
            maximum=20,
        )
        self.assertEqual(
            [rows[0]["dataset_id"], rows[1]["dataset_id"]],
            [value["dataset_id"] for value in found.rows],
        )
        self.assertEqual(
            [["opensearch-bm25", "opensearch-knn"], ["opensearch-bm25"]],
            [value["searchers"] for value in found.rows],
        )


def test_the_search_gets_the_datasets_that_its_filters_need(monkeypatch):
    """The formats we worked out, and the periods that only a title names."""
    rows = report("空拍", count=4)["results"]
    pictures, tables, titled, dated = (row["dataset_id"] for row in rows)
    bundle = SimpleNamespace(
        documents=rows,
        manifest_sha256="b" * 64,
        condition_metadata={
            pictures: evidence_document(resource(declared="PNG")),
            tables: evidence_document(resource(declared="CSV")),
            titled: condition_document(title=("2024", "2024")),
            dated: condition_document("2024", "2024", title=("2024", "2024")),
        },
    )
    sent = []

    class Client(index.IndexClient):
        def __init__(self, bundle, _excluded):
            self.by_id = {row["dataset_id"]: row for row in bundle.documents}

    def recall(client, *_, **kwargs):
        sent.append((client.format_keys, client.title_periods))
        return [], {}, False

    monkeypatch.setattr(index, "IndexClient", Client)
    monkeypatch.setattr(index, "sealed_bundle", lambda _: bundle)
    monkeypatch.setattr(pipeline, "retrieve_with_embedding", recall)
    settings = Mock(manifest_sha256="b" * 64)
    payload = {"query": "空拍", "top_k": 5, "withdrawn": []}
    for wanted in (
        {},
        {"formats": formats(["PNG"], exclude=["CSV"])},
        CONDITIONS,
    ):
        index.retrieve_from_index({**payload, "conditions": wanted}, settings)
    assert sent[:2] == [(None, None), ({"PNG": [pictures]}, None)]
    assert sent[2][0] is None
    assert list(sent[2][1]) == [titled]
