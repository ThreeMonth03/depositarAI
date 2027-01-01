"""Compiler contracts, independent predicate oracle and safe query
boundaries.
"""

import itertools
import unittest
from copy import deepcopy
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from depositarai.api.retrieval import index as retrieval
from depositarai.api.retrieval import query as compiler
from depositarai.api.retrieval.index import (
    IndexClient,
    outside_choices,
    place_state,
)
from depositarai.catalog import spatial
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
)
from depositarai.conditions import index_fields as index
from depositarai.conditions.predicates import condition_fields, time_relation
from depositarai.conditions.query import (
    compile_filters,
    supplemental_formats,
    validate_conditions,
)
from tests.support.dataset_fixtures import (
    classify,
    condition_document,
    evidence_document,
    formats,
    resource,
    upload,
)
from tests.support.sealed_catalog_fixture import evaluate

# So few days that many periods begin or end on the same one.
DAYS = st.dates(date(2020, 1, 1), date(2020, 1, 6))
PERIOD = st.tuples(DAYS, DAYS).map(sorted)


def time_filters(queries, *, title_periods=None):
    """Compile each period once for all the records it will search."""
    for period in queries:
        cond = {"time": period}
        args = ("水質", cond, "a" * 64)
        lexical = compiler.retrieval_query(
            *args, branch="lexical", title_periods=title_periods
        )
        vector = compiler.retrieval_query(
            *args,
            branch="vector",
            vector=[0.1] * 768,
            title_periods=title_periods,
        )
        nested = vector["query"]["bool"]["must"][0]["nested"]
        outer = lexical["query"]["bool"]["filter"][0]
        inner = nested["query"]["knn"][index.VECTOR_FIELD]["filter"]
        yield cond, [f["bool"]["filter"][1] for f in (outer, inner)]


def translated_filters(cond, *, title_periods=None):
    return {
        name: compiler._translate(node)
        for name, node in compile_filters(
            cond, title_periods=title_periods
        ).items()
    }


class IndexFilterTests(unittest.TestCase):
    def test_containment_includes_equal_boundaries(self):
        for start, end, low, high, expected in (
            ("2020-01-01", "2020-03-01", "2020-01-01", "2020-03-01", "covers"),
            ("2020-01-01", "2020-03-01", "2020-01-01", "2020-04-01", "inside"),
            ("2020-01-01", "2020-03-01", "2019-01-01", "2020-03-01", "inside"),
            ("2020-01", "2020-02", "2020-01-31", "2020-03", None),
            ("2020-02", "2020-03", "2020-01", "2020-03-01", None),
        ):
            coverage = {"start": start, "end": end, "status": "complete"}
            asked = {"start": low, "end": high}
            self.assertEqual(time_relation(coverage, asked), expected)

    def test_only_certain_containment_is_labelled(self):
        for start, end, low, high in (
            ("2018", "2024", "2020", "2024"),
            ("2020", "2024", "2020", "2022"),
            ("2020", "2022", "2020-06", "2021"),
            ("2020", "2021", "2020-06", "2022"),
            ("2020", "2022", "2019", "2022-06"),
            ("2020", "2022", "2021", None),
            ("2020", "2022", None, "2021"),
        ):
            coverage = {"start": start, "end": end, "status": "complete"}
            asked = {"start": low, "end": high}
            self.assertIsNone(time_relation(coverage, asked))
        coverage["source"] = "title"
        asked = {"start": "2021", "end": "2021"}
        self.assertIsNone(time_relation(coverage, asked))

    def test_a_point_outside_a_box_stays_outside_in_a_partial_district(self):
        box = "bbox:121.5640000,25.0330000,121.5650000,25.0340000"
        row = {
            "extent": {"provenance": "file_coordinates", "codes": ["63000020"]}
        }
        self.assertEqual("outside", place_state("a", row, frozenset(), box))
        row["extent"]["provenance"] = "inferred_region"
        self.assertEqual("unknown", place_state("a", row, frozenset(), box))

    def test_a_format_match_cannot_replace_a_missing_topic(self):
        row = condition_document(formats=["CSV"])
        record = self._flat_catalog_doc(row) | {"title": "rainfall"}
        query = compiler.retrieval_query(
            "volcano",
            {"formats": formats(["CSV"])},
            "a" * 64,
            branch="lexical",
        )["query"]
        self.assertTrue(evaluate(query["bool"]["filter"][0], record))
        self.assertFalse(evaluate(query, record))
        self.assertTrue(evaluate(query, record | {"title": "volcano"}))

    def test_exact_urls_use_the_same_public_and_condition_filters(self):
        url = "https://data.depositar.io/dataset/76576"
        conditions = {"formats": formats(["CSV"])}
        options = {
            "query": "river surveys",
            "conditions": conditions,
            "bundle_id": "a" * 64,
            "dataset_filter": {"ids": {"values": ["allowed"]}},
        }
        lexical = compiler.retrieval_query(branch="lexical", **options)[
            "query"
        ]
        exact = compiler.retrieval_query(
            branch="exact", exact_urls=[url], **options
        )["query"]
        self.assertEqual(lexical["bool"]["filter"], exact["bool"]["filter"])
        self.assertEqual(exact["bool"]["must"], [{"terms": {"url": [url]}}])

    def test_map_exact_recall_keeps_named_datasets_inside_and_unknown(self):
        client = IndexClient.__new__(IndexClient)
        client.bundle = Mock(bundle_id="a" * 64, recipe_version=7)
        client.excluded = frozenset()
        client.map_area = True
        place = "county:63000"
        client.area_filter = retrieval.area_filter(place)
        client.exact_urls = ("one", "two", "three")
        with patch.object(client, "_checked_hits", return_value=[]) as search:
            client.exact_recall("rain", {"place": place})
        query = search.call_args.args[0]["query"]
        row = self._flat_catalog_doc(condition_document())
        row[spatial.PROVENANCE] = "unknown"
        for url, county, kept in (
            ("one", "63000", True),
            ("two", None, True),
            ("three", "65000", False),
        ):
            row["url"] = url
            row[spatial.INFERRED_COUNTY] = county
            self.assertEqual(kept, evaluate(query, row))

    def test_mapping_and_projection_are_explicit_and_do_not_mutate(self):
        source = condition_document("2020", "2024-02", formats=["csv", "PDF"])
        before = deepcopy(source)
        projected = index.metadata(source, "a" * 64)
        fields = index.mapping()["properties"][index.FIELD]
        self.assertEqual(fields["dynamic"], "strict")
        self.assertEqual(set(projected), set(fields["properties"]))
        self.assertEqual(source, before)
        self.assertEqual(projected["schema"], index.VERSION)
        self.assertEqual(projected["catalog"], "a" * 64)
        for name in ("start_lo", "start_hi", "end_lo", "end_hi"):
            self.assertEqual(fields["properties"][name], {"type": "integer"})

    def test_literal_extensions_are_one_exact_keyword_field(self):
        properties = index.mapping()["properties"][index.FIELD]["properties"]
        self.assertEqual(properties["extensions"], {"type": "keyword"})
        self.assertEqual(
            properties["extensions_complete"], {"type": "boolean"}
        )
        projected = index.metadata(
            evidence_document(
                resource(upload("Monitoring.ABC123")),
                resource("https://www.youtube.com/watch?v=fixture1"),
            ),
            "a" * 64,
        )
        self.assertEqual(projected["extensions"], ["abc123"])
        self.assertIs(projected["extensions_complete"], True)

    def test_index_requires_a_verified_bundle_identity(self):
        for value in ("", "A" * 64, "a" * 63):
            with self.assertRaises(ValueError):
                index.metadata(condition_document(), value)

    def test_empty_supplemental_index_excludes_only_complete_rows(self):
        group = {"formats": formats(["PNG"])}
        for listed, state in ((["PDF"], "outside"), ([""], "unknown")):
            flat = self._flat_catalog_doc(condition_document(formats=listed))
            filters = compile_filters(group, format_keys={"PNG": []})
            translated = {
                name: compiler._translate(node)
                for name, node in filters.items()
            }
            self.assert_translated(translated, flat, state)

    def test_query_accepts_indexed_and_supplemental_formats_together(self):
        group = {"mode": "all", "include": ["CSV", "PNG"], "exclude": ["XML"]}
        self.assertEqual(
            validate_conditions({"formats": group})["formats"],
            ("all", ("CSV", "PNG"), ("XML",)),
        )
        for value in ("unknown", ["CSV"], None):
            with self.assertRaises(ValueError):
                validate_conditions({"formats": {**group, "include": [value]}})

    def test_legacy_capture_recovers_supplemental_declared_formats(self):
        document = {"resource_declared_formats": [" .GEOTIF ", " CSV "]}
        self.assertEqual({"GEOTIFF"}, supplemental_formats(document))

    def test_added_formats_match_verified_suffixes_and_declarations(self):
        for name, label, suffix in (
            ("7Z", "7z", "7z"),
            ("PNG", "PNG", "png"),
            ("DOCX", "DOCX", "docx"),
            ("HEIC", "image/heic", "heic"),
            ("WAV", "audio/x-wav", "wav"),
            ("KML", " kml ", "kml"),
            ("GEOTIFF", "GEOTIF", None),
        ):
            for row, expected in (
                (
                    resource(upload(f"field.{suffix or 'tiff'}")),
                    "match" if suffix else "outside",
                ),
                (resource(declared=label), "match"),
                (resource(upload("field.pdf")), "outside"),
                (resource(), "unknown"),
            ):
                with self.subTest(name=name, row=row):
                    document = evidence_document(row)
                    declared = supplemental_formats(document)
                    listed = {name} & declared
                    flat = {
                        f"{index.FIELD}.{key}": value
                        for key, value in index.metadata(
                            document, "a" * 64
                        ).items()
                    }
                    flat["_id"] = "one"
                    opposite = {"match": "outside", "outside": "match"}
                    for group, state in (
                        (formats([name]), expected),
                        (
                            formats(exclude=[name]),
                            opposite.get(expected, "unknown"),
                        ),
                    ):
                        conditions = {"formats": group}
                        actual = classify(
                            condition_fields(document),
                            conditions,
                            declared=declared,
                        )
                        self.assertEqual(state, actual)
                        query = compiler.condition_filter(
                            conditions,
                            format_keys={name: ["one"] for name in listed},
                        )
                        self.assertEqual(
                            state != "outside", evaluate(query, flat)
                        )

    def test_supplemental_formats_preserve_distinct_containers_and_types(self):
        for label, filename, expected in (
            ("JPEG", "photo.jpg", set()),
            ("image/heic", "photo.heic", {"HEIC"}),
            ("image/heif", "photo.heif", set()),
            ("image/tiff", "detail.tiff", set()),
            ("GPKG", "backup.sqlite", {"GPKG"}),
            ("SQLITE", "backup.sqlite", set()),
            ("CSV.GZ", "one.csv.gz", set()),
            ("CSV", "one.csv.gz", set()),
            ("TAR", "two.tar", {"TAR"}),
            ("application/vnd.rar", "three.rar", {"RAR"}),
            ("KML", "locations.kmz", {"KML", "KMZ"}),
        ):
            with self.subTest(label=label, filename=filename):
                document = evidence_document(resource(upload(filename), label))
                self.assertEqual(expected, supplemental_formats(document))

    def test_mixed_filters_keep_partial_endpoint_and_suffix_exclusion(self):
        conditions = {
            "time": {"start": "2020", "end": "2020"},
            "formats": formats(["HEIC"]),
            "extensions": formats(["txt"], exclude=["gz"]),
        }
        for suffix, expected in (("txt", "match"), ("gz", "outside")):
            with self.subTest(suffix=suffix):
                document = evidence_document(
                    resource(upload("survey.txt")),
                    resource(upload(f"photo.{suffix}")),
                    resource(upload("thumbnail.heic")),
                    end="2020-06",
                )
                state = classify(
                    condition_fields(document),
                    conditions,
                    declared=supplemental_formats(document),
                )
                self.assertEqual(expected, state)
                flat = {
                    f"{index.FIELD}.{key}": value
                    for key, value in index.metadata(
                        document, "a" * 64
                    ).items()
                }
                flat["_id"] = "one"
                compiled = compile_filters(
                    conditions, format_keys={"HEIC": ["one"]}
                )
                for name in ("match", "outside"):
                    self.assertEqual(
                        expected == name,
                        evaluate(compiler._translate(compiled[name]), flat),
                    )

    def test_catalog_filters_run_before_each_branch_limit(self):
        conditions = {
            "time": {"start": "2024", "end": "2024"},
            "formats": formats(["TIFF"]),
            "publisher": formats(["Lab A", "Lab B"], exclude=["Lab C"]),
            "data_type": formats(["科學資料", "影像"], exclude=["文件"]),
            "language": formats(["英文", "中文"], exclude=["日文"]),
        }
        base = {
            **evidence_document(
                resource(upload("scan.tiff")), start="2024", end="2024"
            ),
            "publisher": ["Lab B"],
            "data_type": ["影像"],
            "language": ["英文"],
        }
        records = [
            {**base, "publisher": ["Lab C"]},
            {**base, "data_type": ["影像", "文件"]},
            {**base, "language": ["英文", "日文"]},
            {**base, "language": []},
            {**base, "temporal": {"start": "2022", "end": "2022"}},
            base,
            {**base, "publisher": ["Lab A"], "data_type": ["科學資料"]},
        ]
        self.assertEqual(
            [
                "outside",
                "outside",
                "outside",
                "unknown",
                "outside",
                "match",
                "match",
            ],
            [classify(condition_fields(row), conditions) for row in records],
        )
        self.assertTrue(
            index.metadata(
                evidence_document(resource(declared="TIF")), "a" * 64
            )["format_TIFF"]
        )
        self.assertTrue(
            index.metadata(
                evidence_document(resource(upload("scan.tif"))), "a" * 64
            )["format_TIFF"]
        )
        ids = [str(UUID(int=i, version=4)) for i in range(len(records))]
        catalog = CatalogBundle(
            "a" * 64, "b" * 64, (), {}, dict(zip(ids, records))
        )
        client = IndexClient.__new__(IndexClient)
        client.excluded = outside_choices(
            catalog, validate_conditions(conditions)
        )
        self.assertEqual({*ids[:3]}, client.excluded)
        client.by_id = dict.fromkeys(ids)
        for branch in ("lexical", "vector"):
            body = compiler.retrieval_query(
                "maps",
                conditions,
                "a" * 64,
                branch=branch,
                vector=[1.0] * 768,
                dataset_filter=client.dataset_filter,
            )
            query = body["query"]["bool"]
            filters = query["filter"][0]
            if branch == "vector":
                vector_query = query["must"][0]["nested"]["query"]["knn"]
                filters = vector_query[index.VECTOR_FIELD]["filter"]
            found = [
                i
                for i, row in enumerate(records)
                if evaluate(
                    filters, self._flat_catalog_doc(row) | {"_id": ids[i]}
                )
            ][: body["size"]]
            self.assertEqual([3, 5, 6], found, branch)
            self.assertEqual(compiler.MAX_TOP_K, body["size"])

    def _flat_catalog_doc(self, row):
        return {
            **{
                index.FIELD + "." + field: value
                for field, value in index.metadata(row, "a" * 64).items()
            },
            "label": [CATALOG_LABEL],
            "virtual_host": [CATALOG_VIRTUAL_HOST],
            "role": [CATALOG_SEARCH_ROLE],
        }

    def test_v6_projection_never_enters_results(self):
        current = self._flat_catalog_doc(condition_document())
        old = {**current, index.FIELD + ".schema": "time-format-v6"}
        self.assertTrue(evaluate(compiler.condition_filter({}), current))
        self.assertFalse(evaluate(compiler.condition_filter({}), old))

    def test_filter_retains_matches_and_unknowns_from_independent_reference(
        self,
    ):
        dates = [
            None,
            "2019",
            "2020",
            "2020-06",
            "2020-06-15",
            "2025",
            "invalid",
        ]
        conditions = [
            {},
            {"time": {"start": "2020", "end": "2020"}},
            {"time": {"start": "2020-06", "end": "2020-06"}},
            {"time": {"start": None, "end": "2020"}},
            {"time": {"start": "2020", "end": None}},
            {"formats": formats(["CSV"])},
            {"formats": formats(["CSV", "PDF"])},
            {"formats": formats(["CSV", "PDF"], mode="all")},
            {"formats": formats(exclude=["ZIP"])},
            {"formats": formats(["CSV"], exclude=["ZIP", "PDF"])},
            {
                "time": {"start": "2020", "end": "2020"},
                "formats": formats(["CSV", "JSON"], exclude=["ZIP"]),
            },
        ]
        declared = (
            [],
            ["CSV"],
            ["pdf"],
            ["XML"],
            ["CSV", ""],
            ["CSV", "PDF"],
            ["CSV", "ZIP"],
            ["URL"],
            ["CSV.GZ", "PDF"],
        )
        filters = [
            (c, compiler.condition_filter(c), translated_filters(c))
            for c in conditions
        ]
        for start, end, listed in itertools.product(dates, dates, declared):
            doc = condition_document(start, end, formats=listed)
            meta = condition_fields(doc)
            flat = self._flat_catalog_doc(doc)
            for cond, filt, translated in filters:
                state = classify(meta, cond)
                self.assert_translated(translated, flat, state)
                self.assertEqual(evaluate(filt, flat), state != "outside")

    def test_extension_filter_agrees_with_reference_classifier(self):
        video = resource("https://www.youtube.com/watch?v=fixture1")
        candidates = {
            "A": resource(upload("monitoring.ABC123")),
            "B": resource(upload("monitoring.xabc123")),
            "C": resource("https://example.test/download?filename=x.abc123"),
            "D": resource(upload("monitoring.csv.gz")),
            "E": resource(upload("boundaries.zip"), "SHP"),
            "F": video,
            "N": resource(upload("README")),
            # Links without a trusted file name stay unknown in both paths.
            "R": resource("https://doi.org/10.5281/zenodo.1234567"),
            "K": resource("https://www.google.com/maps/d/kml?mid=Fixture1"),
        }
        conditions = [
            {"extensions": formats(["abc123"])},
            {"extensions": formats(["csv.gz", "zip"])},
            {"extensions": formats(["csv.gz", "gz"], mode="all")},
            {"extensions": formats(exclude=["zip"])},
            {"extensions": formats(["abc123"], exclude=["gz", "zip"])},
            {
                "formats": formats(["SHP"]),
                "extensions": formats(exclude=["abc123"]),
            },
        ]
        documents = [
            evidence_document(*(candidates[name] for name in names))
            for size in (0, 1, 2)
            for names in itertools.combinations(sorted(candidates), size)
        ]
        states = set()
        filters = [(c, compiler.condition_filter(c)) for c in conditions]
        for doc in documents:
            meta = condition_fields(doc)
            flat = self._flat_catalog_doc(doc)
            for cond, filt in filters:
                state = classify(meta, cond)
                states.add(state)
                with self.subTest(doc=doc["resource_evidence"], cond=cond):
                    self.assertEqual(evaluate(filt, flat), state != "outside")
        self.assertEqual(states, {"match", "outside", "unknown"})

    def test_extension_values_are_exact_keyword_terms(self):
        query = compiler.condition_filter(
            {"extensions": formats(["abc123"], exclude=["csv.gz"])}
        )
        text = str(query)
        self.assertIn(
            "{'terms': {'%s.extensions': ['abc123']}}" % index.FIELD, text
        )
        self.assertIn(
            "{'terms': {'%s.extensions': ['csv.gz']}}" % index.FIELD, text
        )
        for unsafe in (
            "wildcard",
            "prefix",
            "regexp",
            "query_string",
            "script",
            "fuzzy",
        ):
            self.assertNotIn(unsafe, text)

    def test_missing_or_mismatched_schema_is_not_treated_as_unknown(self):
        for conditions, flat in itertools.product(
            (
                {},
                {"time": {"start": "2020", "end": None}},
                {"formats": formats(["CSV"])},
                {"formats": formats(exclude=["ZIP"])},
            ),
            ({}, {index.FIELD + ".schema": "unsupported-schema"}),
        ):
            with self.subTest(conditions=conditions, flat=flat):
                self.assertFalse(
                    evaluate(compiler.condition_filter(conditions), flat)
                )

    def test_invalid_conditions_and_unimplemented_geo_fail_closed(self):
        for value in (
            None,
            {"query": {"match_all": {}}},
            {"formats": ["CSV"]},
            {"formats": formats(["CSV OR *"])},
            {"formats": formats()},
            {"formats": formats(mode="all", exclude=["ZIP"])},
            {"formats": formats(["CSV"], exclude=["CSV"])},
            {"formats": formats(["CSV"] * 2)},
            {"formats": formats(["CSV", "PDF", "ZIP", "JSON", "SHP"])},
            {"formats": {**formats(["CSV"]), "scope": "resource"}},
            {"bbox": [0, 0, 1, 1]},
        ):
            with self.assertRaises(ValueError):
                compiler.condition_filter(value)

    def test_same_filter_in_lexical_vector_and_outer_boundary(self):
        for conditions in (
            {"formats": formats(["CSV"])},
            {"extensions": formats(["abc123"], exclude=["zip"])},
        ):
            args = ("去年水質 CSV", conditions, "a" * 64)
            lexical = compiler.retrieval_query(*args, branch="lexical")
            vector = compiler.retrieval_query(
                *args, branch="vector", vector=[0.1] * 768
            )
            filt = lexical["query"]["bool"]["filter"][0]
            with self.subTest(conditions=conditions):
                self.assertEqual(vector["query"]["bool"]["filter"], [filt])
                nested = vector["query"]["bool"]["must"][0]["nested"]
                self.assertEqual(
                    nested["query"]["knn"][index.VECTOR_FIELD]["filter"], filt
                )

    def test_opensearch_accepts_the_longest_question(self):
        for text, pairs, before, now in (
            ("水質", 1, 3, 5),
            ("word " * 102, 102, 3, 5),
            ("水" * 180, 179, 3, 5),
            ("水" * 181, 180, 3, 3),
            ("a " * 256, 256, 3, 3),
            ("水" * 300, 299, 3, 3),
            ("水" * 301, 300, 1, 1),
            ("水" * 512, 511, 1, 1),
            ("臺灣河川水質，" * 73, 365, 1, 1),
        ):
            for version, fields in ((6, before), (7, now)):
                body = compiler.retrieval_query(
                    text,
                    {},
                    "a" * 64,
                    branch="lexical",
                    recipe_version=version,
                )
                [ranked] = body["query"]["bool"]["must"]
                found = ranked["multi_match"]["fields"]
                self.assertEqual(fields, len(found))
                self.assertIn("content", found)
                self.assertLess(pairs * len(found), 1000)

    def test_both_branches_choose_among_the_same_datasets(self):
        ids = [f"d-{n}" for n in range(4)]
        args = ("水質", {"formats": formats(["CSV"])}, "a" * 64)
        clause = {"bool": {"must_not": [{"ids": {"values": ids[2:]}}]}}
        lexical = compiler.retrieval_query(
            *args, branch="lexical", dataset_filter=clause
        )
        vector = compiler.retrieval_query(
            *args, branch="vector", vector=[0.1] * 768, dataset_filter=clause
        )
        nested = vector["query"]["bool"]["must"][0]["nested"]
        self.assertEqual(nested["score_mode"], "max")
        for filt in (
            lexical["query"]["bool"]["filter"][0],
            nested["query"]["knn"][index.VECTOR_FIELD]["filter"],
        ):
            self.assertEqual(filt["bool"]["filter"][-1], clause)
            self.assertEqual(
                [evaluate(clause, {"_id": key}) for key in ids],
                [True, True, False, False],
            )

    def assert_translated(self, compiled, flat, state):
        for name, node in compiled.items():
            self.assertEqual(evaluate(node, flat), state == name, name)

    def assert_prefilters(self, prefilters, flat, state):
        for filt in prefilters:
            self.assertEqual(evaluate(filt, flat), state != "outside")

    def test_file_years_agree_in_both_prefilters_and_the_recheck(self):
        # Each branch's condition filter keeps exactly what the reference
        # classifier does not call outside. 2010 and 2030 straddle a 2020
        # query without lying in it.
        dates = (None, "2019", "2020-06", "2025", "invalid")
        years = ((), (2020,), (2018, 2026), (2010, 2030), (2015,))
        queries = (
            {"start": "2020", "end": "2020"},
            {"start": "2020-06-01", "end": "2020-06-01"},
            {"start": "2015", "end": "2015"},
            {"start": "2021", "end": "2024"},
            {"start": None, "end": "2018"},
            {"start": "2026", "end": None},
        )
        seen = set()
        filters = list(time_filters(queries))
        for start, end in itertools.product(dates, repeat=2):
            initial = condition_fields(condition_document(start, end))
            for found in years:
                doc = condition_document(start, end, file_years=found)
                meta = condition_fields(doc)
                flat = self._flat_catalog_doc(doc)
                for cond, prefilters in filters:
                    state = classify(meta, cond)
                    before = classify(initial, cond)
                    outside = bool(meta["file_years_outside_coverage"])
                    seen.add((before, state, outside))
                    with self.subTest(
                        start=start, end=end, years=found, q=cond["time"]
                    ):
                        self.assert_prefilters(prefilters, flat, state)
        # Out-of-coverage years withhold some mismatches and keep others;
        # they change no other state.
        self.assertIn(("outside", "unknown", True), seen)
        self.assertIn(("outside", "outside", True), seen)
        self.assertEqual(
            {(b, a) for b, a, _ in seen if b != a}, {("outside", "unknown")}
        )

    def test_a_title_spanning_the_query_needs_no_index_exception(self):
        row = condition_document(title=("2024", "2024"))
        bundle = SimpleNamespace(condition_metadata={"titled": row})
        with patch.object(retrieval, "sealed_bundle", return_value=bundle):
            periods = retrieval._title_periods(Mock())
        cond = {"time": {"start": "2024-05", "end": "2024-05"}}
        filters = compiler.condition_filter(cond, title_periods=periods)
        self.assertNotIn("titled", str(filters))
        self.assertTrue(evaluate(filters, self._flat_catalog_doc(row)))

    def test_title_periods_agree_in_both_prefilters_and_the_recheck(self):
        # Every branch filter and both compiled filters give the state the
        # reference classifier computes from the same projection.
        dates = (None, "2019", "2024-06", "invalid")
        titles = (None, ("2025-05", "2025-05"), ("2019", "2020"))
        periods = {
            "2025-05": (
                date(2025, 5, 1).toordinal(),
                date(2025, 5, 31).toordinal(),
            ),
            "2019": (
                date(2019, 1, 1).toordinal(),
                date(2020, 12, 31).toordinal(),
            ),
        }
        cond = {"time": {"start": "2025", "end": "2025"}}
        outside = compile_filters(cond, title_periods=periods)["outside"]
        self.assertNotIn("meta._id", str(outside))
        years = ((), (2023,))
        queries = (
            {"start": "2023", "end": "2023"},
            {"start": "2024", "end": "2024"},
            {"start": "2025", "end": "2025"},
            {"start": "2025-05-10", "end": "2025-05-10"},
            {"start": "2020", "end": "2020"},
            {"start": None, "end": "2018"},
            {"start": "2024", "end": None},
        )
        seen = set()
        filters = [
            (cond, prefilters, translated_filters(cond, title_periods=periods))
            for cond, prefilters in time_filters(
                queries, title_periods=periods
            )
        ]
        for start, end, found in itertools.product(dates, dates, years):
            initial = condition_fields(
                condition_document(start, end, file_years=found)
            )
            for title in titles:
                doc = condition_document(
                    start, end, file_years=found, title=title
                )
                meta = condition_fields(doc)
                flat = self._flat_catalog_doc(doc)
                flat["_id"] = (
                    title[0]
                    if title and meta["time_source"] == "title"
                    else "other"
                )
                for cond, prefilters, compiled in filters:
                    state = classify(meta, cond)
                    before = classify(initial, cond)
                    seen.add((start is None and end is None, before, state))
                    with self.subTest(
                        start=start, end=end, title=title, q=cond["time"]
                    ):
                        self.assert_prefilters(prefilters, flat, state)
                        self.assert_translated(compiled, flat, state)
        # A title resolves some unknowns and leaves nearby periods uncertain.
        changed = {(absent, b, a) for absent, b, a in seen if b != a}
        self.assertEqual(
            changed,
            {(True, "unknown", "match"), (True, "unknown", "outside")},
        )
        self.assertIn((True, "unknown", "unknown"), seen)

    def test_time_match_and_outside_filters_agree_with_the_classifier(self):
        # Both translated filters, evaluated on the indexed fields, give the
        # state the classifier computes from the same projection.
        dates = (
            None,
            "2021",
            "2021-12",
            "2022",
            "2022-02",
            "2022-06-15",
            "2023-01",
            "invalid",
        )
        queries = (
            ("2022", "2022"),
            ("2022-06", "2022-06"),
            ("2022-02-01", "2022-02-01"),
            ("2022-02", "2022-12"),
            ("2021", "2023"),
            (None, "2022"),
            ("2022", None),
        )
        seen = set()
        conditions = [
            {"time": {"start": low, "end": high}} for low, high in queries
        ]
        filters = [(c, translated_filters(c)) for c in conditions]
        for start, end, years in itertools.product(
            dates, dates, ((), (2022,))
        ):
            doc = condition_document(start, end, file_years=years)
            meta = condition_fields(doc)
            flat = self._flat_catalog_doc(doc)
            for cond, compiled in filters:
                state = classify(meta, cond)
                seen.add((meta["time_status"], state))
                with self.subTest(start=start, end=end, years=years, q=cond):
                    self.assert_translated(compiled, flat, state)
        for status in ("complete", "partial"):
            for state in ("match", "unknown", "outside"):
                self.assertIn((status, state), seen)

    @given(covered=PERIOD, asked=PERIOD)
    def test_one_common_day_is_enough(self, covered, asked):
        first, last = (day.isoformat() for day in covered)
        document = condition_document(first, last)
        low, high = (day.isoformat() for day in asked)
        conditions = {"time": {"start": low, "end": high}}
        common = covered[0] <= asked[1] and asked[0] <= covered[1]
        state = "match" if common else "outside"
        self.assertEqual(
            classify(condition_fields(document), conditions), state
        )
        fields = self._flat_catalog_doc(document)
        self.assert_translated(translated_filters(conditions), fields, state)

    def test_unsafe_vectors_rejected(self):
        for vec in (
            None,
            [1],
            [0.0] * 768,
            [float("nan")] * 768,
            [True] * 768,
        ):
            with self.assertRaisesRegex(ValueError, "768-dimensional query"):
                compiler.retrieval_query(
                    "水質", {}, "a" * 64, branch="vector", vector=vec
                )
        with self.assertRaises(ValueError):
            compiler.catalog_filter("* OR private")

    def test_user_text_is_not_query_dsl(self):
        query = compiler.retrieval_query(
            "水質 OR river-bank", {}, "a" * 64, branch="lexical"
        )
        match = query["query"]["bool"]["must"][0]["multi_match"]
        self.assertEqual(match["query"], "水質 or river bank")
        self.assertEqual(match["operator"], "or")
        self.assertNotIn("query_string", str(query))
        self.assertNotIn("script", str(query))

    def test_short_names_only_boost_a_phrase_inside_the_required_hits(self):
        for raw in ("新店溪流量", "新 店 溪 流 量"):
            body = compiler.retrieval_query(
                raw, {}, "a" * 64, branch="lexical"
            )["query"]["bool"]
            self.assertEqual(
                body["must"],
                [
                    {
                        "multi_match": {
                            "query": "新店溪流量",
                            "fields": [
                                "title^2",
                                "content",
                                "important_content^2",
                            ],
                            "type": "best_fields",
                            "operator": "or",
                        }
                    }
                ],
            )
            self.assertEqual(body["minimum_should_match"], 0)
            phrase = body["should"][0]["match_phrase"]["title"]
            self.assertEqual(phrase["query"], "新店溪流量")
            self.assertTrue(0 < phrase["boost"] < 1)
        for raw in ("河川", "河川 水質", "river flow", "新店溪流量監測"):
            body = compiler.retrieval_query(
                raw, {}, "a" * 64, branch="lexical"
            )["query"]["bool"]
            self.assertNotIn("should", body)
            self.assertEqual(body["must"][0]["multi_match"]["query"], raw)

    def test_a_role_with_the_deny_prefix_hides_a_document(self):
        self.assertEqual(
            compiler.catalog_filter("a" * 64)["bool"]["must_not"],
            [{"term": {"role": "DRdepositar_catalog"}}],
        )

    def test_bundle_identity_uses_an_exact_keyword(self):
        self.assertEqual(
            index.mapping()["properties"][index.FIELD]["properties"][
                "catalog"
            ],
            {"type": "keyword"},
        )
        self.assertEqual(
            compiler.catalog_filter("a" * 64)["bool"]["filter"][0],
            {"term": {index.FIELD + ".catalog": "a" * 64}},
        )
        with self.assertRaises(ValueError):
            index.metadata(condition_document(), "* OR private")
