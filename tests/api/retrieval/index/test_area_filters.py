"""Check spatial queries and the evidence for a place or area."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.api.retrieval import index
from depositarai.api.retrieval.query import retrieval_query
from depositarai.catalog import embedding, spatial
from depositarai.conditions import index_fields
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import validate_conditions
from tests.api.retrieval.fixtures.index import BINDING, INDEX, IndexCase
from tests.support.dataset_fixtures import (
    IDS,
    condition_document,
    evidence_document,
    formats,
    resource,
    upload,
)
from tests.support.sealed_catalog_fixture import evaluate


class IndexBoundaryTests(IndexCase):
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
