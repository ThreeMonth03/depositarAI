"""Offline contract tests: unknown is neither a positive nor a silent
exclusion.
"""

import hashlib
import random
import unittest
from copy import deepcopy
from datetime import date
from unittest.mock import patch

from depositarai.catalog import geometry, geometry_limits, spatial
from depositarai.conditions.predicates import (
    checked_bbox,
    condition_fields,
    date_bounds,
)
from depositarai.conditions.query import (
    classify_parts,
    compile_filters,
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


def _merged_townships(towns):
    keys = sorted(towns)
    adjacent = sorted(
        {
            tuple(sorted((code, neighbor)))
            for code in keys
            for neighbor in spatial.areas()[code][1]
            if neighbor in towns and code != neighbor
        }
    )
    rng = random.Random(1139)
    pairs = set(rng.sample(adjacent, 248))
    while len(pairs) < 496:
        pairs.add(tuple(sorted(rng.sample(keys, 2))))
    for pair in sorted(pairs):
        coordinates = []
        for code in pair:
            shape = towns[code]
            if shape["type"] == "Polygon":
                coordinates.append(shape["coordinates"])
            else:
                coordinates.extend(shape["coordinates"])
        yield {"type": "MultiPolygon", "coordinates": coordinates}


class SpatialBudgetTests(unittest.TestCase):
    def test_publisher_geometry_can_reach_each_structural_limit(self):
        shell = [[0, 0], [17, 0], [17, 17], [0, 17], [0, 0]]
        holes = [
            [[x, y], [x + 0.5, y], [x, y + 0.5], [x, y]]
            for x in range(1, 17)
            for y in range(1, 17)
        ]
        for shape, count in (
            (
                {"type": "MultiPoint", "coordinates": [[0, 0]] * 2048},
                (2048, 0, 2048),
            ),
            (
                {"type": "Polygon", "coordinates": [shell, *holes]},
                (1, 256, 1029),
            ),
            (
                {
                    "type": "LineString",
                    "coordinates": [[0, 0], [1, 1]] * 32768,
                },
                (1, 0, 65536),
            ),
        ):
            with self.subTest(kind=shape["type"]):
                self.assertEqual(count, geometry.publisher_complexity(shape))
                self.assertEqual(shape, geometry.publisher_shape(shape))

    def test_validity_work_limit_uses_publisher_box(self):
        package = {
            "x_min": 121.28,
            "x_max": 121.31,
            "y_min": 24.55,
            "y_max": 24.59,
        }
        expected, _ = spatial.catalog_extent(package)
        ring = [[0, 0], [2, 0], [2, 1], [0, 1], [0, 0]]
        shape = {"type": "Polygon", "coordinates": [ring]}
        work = geometry.Work()
        self.assertEqual(shape, geometry.checked_shape(shape, work))
        validity, exhausted = work.units, work.exhausted
        self.assertFalse(exhausted)
        with patch.object(geometry, "GEOMETRY_WORK_BUDGET", validity):
            self.assertEqual(shape, geometry.publisher_shape(shape))
        with patch.object(geometry, "GEOMETRY_WORK_BUDGET", validity - 1):
            extent, issues = spatial.catalog_extent(
                {**package, "spatial": shape}
            )
        self.assertEqual(["invalid_geometry"], issues)
        self.assertEqual(expected, extent)
        self.assertIn("10004120", extent["codes"])

    def test_validity_and_membership_share_the_budget(self):
        shape = spatial.boundaries()["10004120"]
        validity = geometry.Work()
        parsed = geometry.checked_shape(shape, validity)
        membership = geometry.Work()
        spatial._intersecting_townships(
            parsed, spatial.MEMBERSHIP_TOLERANCE, membership
        )
        self.assertGreater(validity.units, 0)
        self.assertGreater(membership.units, 0)
        total = validity.units + membership.units
        package = {"spatial": shape}
        with patch.object(geometry, "GEOMETRY_WORK_BUDGET", total):
            extent, issues = spatial.catalog_extent(package)
            self.assertEqual([], issues)
            self.assertEqual("geometry", extent["provenance"])
        with patch.object(geometry, "GEOMETRY_WORK_BUDGET", total - 1):
            self.assertIsNotNone(geometry.publisher_shape(shape))
            extent, issues = spatial.catalog_extent(package)
            self.assertEqual(["invalid_geometry"], issues)
            self.assertEqual(spatial.UNKNOWN, extent)

    def test_township_and_merged_boundary_validity(self):
        towns = spatial.boundaries()
        self.assertEqual(368, len(towns))
        for code, shape in towns.items():
            with self.subTest(code=code):
                self.assertIsNotNone(geometry.publisher_shape(shape))
        verdicts = bytes(
            geometry.publisher_shape(shape) is not None
            for shape in _merged_townships(towns)
        )
        # Verdicts from origin/main for these 496 ordered pairs.
        self.assertEqual(
            "3044343e71efaad73ecbacd730ede454805fd11da98c7aeb2e16e205ef8f9dee",
            hashlib.sha256(verdicts).hexdigest(),
        )

    def test_membership_matches_main_on_spatial_fixtures(self):
        point = {"type": "Point", "coordinates": [121.426167, 24.3816479]}
        start, end = [121.28, 24.55], [121.31, 24.59]
        line = {"type": "LineString", "coordinates": [start, end]}
        crossing = {
            "type": "LineString",
            "coordinates": [[121.4, 24.5], [121.7, 24.5]],
        }
        polygon = {
            "type": "Polygon",
            "coordinates": [[start, [121.31, 24.55], end, start]],
        }
        collection = {
            "type": "GeometryCollection",
            "geometries": [point, polygon],
        }
        # Code lists captured from origin/main, with and without tolerance.
        for shape, exact, nearby in (
            (point, ["66000290"], ["10002110", "66000290"]),
            (line, ["10004120"], ["10004120"]),
            (crossing, ["10002110", "10002120"], ["10002110", "10002120"]),
            (polygon, ["10004120"], ["10004120"]),
            (
                collection,
                ["10004120", "66000290"],
                ["10002110", "10004120", "66000290"],
            ),
        ):
            with self.subTest(kind=shape["type"]):
                self.assertEqual(
                    exact, spatial.intersecting_townships(shape, tolerance=0)
                )
                extent, issues = spatial.catalog_extent({"spatial": shape})
                self.assertEqual([], issues)
                self.assertEqual(nearby, extent["codes"])

    def test_multipolygon_validates_touching_boundaries(self):
        shell = [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]
        hole = [[1, 1], [3, 1], [3, 3], [1, 3], [1, 1]]
        for outer, part, accepted in (
            ([shell], [[4, 4], [6, 4], [6, 6], [4, 6], [4, 4]], True),
            ([shell], [[4, 0], [6, 0], [6, 4], [4, 4], [4, 0]], False),
            ([shell], [[0, 2], [2, 1], [2, 3], [0, 2]], False),
            ([shell, hole], [[1, 2], [2, 1.5], [2, 2.5], [1, 2]], True),
        ):
            with self.subTest(part=part):
                shape = {
                    "type": "MultiPolygon",
                    "coordinates": [outer, [part]],
                }
                self.assertEqual(
                    shape if accepted else None,
                    geometry.publisher_shape(shape),
                )

    def test_collection_checks_holes_and_total_positions_before_rings(self):
        ring = [[120, 24], [121, 24], [120, 25], [120, 24]]
        polygon = {"type": "Polygon", "coordinates": [ring]}
        oversized_polygon = {
            "type": "Polygon",
            "coordinates": [ring] * (geometry_limits.MAX_POLYGON_HOLES + 2),
        }
        line = {
            "type": "LineString",
            "coordinates": [[120, 24], [121, 25]]
            * (geometry_limits.MAX_GEOMETRY_POSITIONS // 2),
        }
        for extra in (oversized_polygon, line):
            with self.subTest(kind=extra["type"]):
                shape = {
                    "type": "GeometryCollection",
                    "geometries": [polygon, extra],
                }
                with patch.object(
                    geometry, "_ring", side_effect=AssertionError
                ):
                    self.assertIsNone(geometry.publisher_shape(shape))


class DateTests(unittest.TestCase):
    def test_year_month_day_precision(self):
        for value, low, high, precision in (
            ("1783", "1783-01-01", "1783-12-31", "year"),
            ("2024-02", "2024-02-01", "2024-02-29", "month"),
            ("2023-02", "2023-02-01", "2023-02-28", "month"),
            ("2020-01-02", "2020-01-02", "2020-01-02", "day"),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    date_bounds(value),
                    (
                        date.fromisoformat(low).toordinal(),
                        date.fromisoformat(high).toordinal(),
                        precision,
                    ),
                )

    def test_invalid_dates_not_accepted(self):
        for value in (
            None,
            True,
            2020,
            "",
            "2023-02-29",
            "0000",
            "2024-13",
            "2024-1-",
            "２０２４",
            "2020 ",
            "2020-01-01T00:00:00Z",
            "2020 OR *",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                date_bounds(value)

    def test_unpadded_calendar_fields_are_not_bad_dates(self):
        self.assertEqual(date_bounds("2025-5-12"), date_bounds("2025-05-12"))
        self.assertEqual(date_bounds("2024-2"), date_bounds("2024-02"))
        self.assertEqual(date_bounds("2024-2-9"), date_bounds("2024-02-09"))
        source = condition_document("2025-5-12", None)
        self.assertEqual(condition_fields(source)["time_status"], "partial")
        self.assertEqual(source["temporal"]["start"], "2025-5-12")
        self.assertEqual(
            classify(
                condition_fields(source),
                {"time": {"start": "2020", "end": "2020"}},
            ),
            "outside",
        )

    def test_coarse_endpoint_is_not_full_period_coverage(self):
        meta = condition_fields(condition_document("1783", "1783"))
        self.assertEqual(
            classify(meta, {"time": {"start": "1783", "end": "1783"}}), "match"
        )
        self.assertEqual(
            classify(meta, {"time": {"start": "1783-06", "end": "1783-06"}}),
            "unknown",
        )
        self.assertEqual(
            classify(meta, {"time": {"start": "1784", "end": "1784"}}),
            "outside",
        )

    def test_gap_between_uncertain_endpoints_supports_overlap(self):
        self.assertEqual(
            classify(
                condition_fields(condition_document("2018", "2020")),
                {"time": {"start": "2019-06", "end": "2019-06"}},
            ),
            "match",
        )

    def test_day_boundary_is_inclusive(self):
        meta = condition_fields(condition_document("2020-01-01", "2020-01-31"))
        self.assertEqual(
            classify(
                meta, {"time": {"start": "2020-01-31", "end": "2020-01-31"}}
            ),
            "match",
        )
        self.assertEqual(
            classify(meta, {"time": {"start": "2020-02-01", "end": None}}),
            "outside",
        )

    def test_partial_is_not_silently_infinite(self):
        meta = condition_fields(condition_document("2026-03", None))
        self.assertEqual(
            classify(meta, {"time": {"start": "2025", "end": "2025"}}),
            "outside",
        )
        self.assertEqual(
            classify(meta, {"time": {"start": "2027", "end": "2028"}}),
            "unknown",
        )
        meta = condition_fields(condition_document(None, "2000"))
        self.assertEqual(
            classify(meta, {"time": {"start": "2025", "end": "2025"}}),
            "outside",
        )

    def test_known_endpoint_inside_the_query_proves_overlap(self):
        # The coverage includes that endpoint, whatever the other one is.
        for start, end, query, until in (
            ("2022-02", None, "2022", "2022"),
            ("2022", None, "2022", "2022"),
            ("2026-03", None, "2026", "2028"),
            (None, "2022-06-15", "2022", "2022"),
            (None, "2000", None, "2000"),
            ("2022-02", None, "2020", None),
            # Complete coverage whose end is coarser than the query.
            ("2022-02", "2022", "2022-02", "2022-12"),
        ):
            meta = condition_fields(condition_document(start, end))
            condition = {"time": {"start": query, "end": until}}
            with self.subTest(start=start, end=end, query=(query, until)):
                self.assertEqual(classify(meta, condition), "match")

    def test_coarse_or_outlying_endpoint_stays_unknown(self):
        for start, end, query, until in (
            # A year does not show which month the coverage starts in.
            ("2022", None, "2022-06", "2022-06"),
            (None, "2022", "2022-06", "2022-06"),
            ("2021", None, "2021-06", None),
            # The known endpoint lies before or after the query.
            ("2021-12", None, "2022", "2022"),
            (None, "2023-01", "2022", "2022"),
            # Unordered or unreadable coverage proves nothing.
            ("2022-02", "2021", "2022", "2022"),
            ("2022-02", "2022-13", "2022", "2022"),
        ):
            meta = condition_fields(condition_document(start, end))
            condition = {"time": {"start": query, "end": until}}
            with self.subTest(start=start, end=end, query=(query, until)):
                self.assertEqual(classify(meta, condition), "unknown")

    def test_missing_and_invalid_remain_unknown(self):
        for start, end in (
            (None, None),
            ("2020-02-30", "2021"),
            ("2025", "2020"),
        ):
            with self.subTest(start=start):
                meta = condition_fields(condition_document(start, end))
                self.assertEqual(
                    classify(meta, {"time": {"start": "2010", "end": "2015"}}),
                    "unknown",
                )

    def test_normalization_does_not_mutate_input(self):
        original = condition_document(
            "2018", "2020", [120, 23, 121, 24], ["csv", "PDF"]
        )
        before = deepcopy(original)
        self.assertEqual(condition_fields(original)["start_precision"], "year")
        self.assertEqual(before, original)


class ConditionTests(unittest.TestCase):
    def test_bbox_boundary_and_missing(self):
        query = {"bbox": [120, 23, 121, 24]}
        for box, expected in (
            ([121, 24, 122, 25], "match"),
            ([119, 22, 120, 23], "match"),
            ([121.1, 24, 122, 25], "outside"),
            ([119, 22, 120, 22.9], "outside"),
        ):
            with self.subTest(box=box):
                meta = condition_fields(condition_document(bbox=box))
                self.assertEqual(classify(meta, query), expected)
        self.assertEqual(
            classify(condition_fields(condition_document()), query), "unknown"
        )

    def test_invalid_bbox_is_unknown_data_but_rejected_query(self):
        for bbox in (
            [0, 0, 10**1000, 1],
            [True, 0, 1, 1],
            [0, 0, float("nan"), 1],
            [170, 0, -170, 1],
            [0, -91, 1, 0],
            [0, 0, float("inf"), 1],
            [0, 0, 181, 1],
        ):
            with self.subTest(bbox=bbox):
                with self.assertRaises(ValueError):
                    checked_bbox(bbox)
                self.assertFalse(
                    condition_fields(condition_document(bbox=bbox))[
                        "bbox_known"
                    ]
                )

    def test_format_any_all_exclude_three_values(self):
        cases = (
            (formats(["PDF", "CSV"]), ["pdf"], "match"),
            (formats(["PDF", "CSV"]), ["XLSX"], "outside"),
            (formats(["PDF", "CSV"]), ["XLSX", ""], "unknown"),
            (formats(["PDF", "CSV"]), [], "unknown"),
            (formats(["PDF", "CSV"], mode="all"), ["CSV", "PDF"], "match"),
            (formats(["PDF", "CSV"], mode="all"), ["CSV"], "outside"),
            (formats(["PDF", "CSV"], mode="all"), ["CSV", ""], "unknown"),
            (formats(exclude=["ZIP"]), ["CSV", "PDF"], "match"),
            (formats(exclude=["ZIP"]), ["CSV", "ZIP"], "outside"),
            (formats(exclude=["ZIP", "PDF"]), ["CSV", "ZIP"], "outside"),
            (formats(exclude=["ZIP", "PDF"]), ["CSV", ""], "unknown"),
            (formats(exclude=["ZIP"]), ["CSV", ""], "unknown"),
            (formats(exclude=["ZIP"]), ["CSV", "URL"], "unknown"),
            (formats(exclude=["ZIP"]), ["RAR、.CSV、.PDF"], "unknown"),
            (formats(exclude=["ZIP"]), ["application/zip"], "outside"),
            (formats(exclude=["JPEG"]), ["jpg"], "outside"),
            (formats(["CSV"]), ["CSV.GZ"], "unknown"),
            (formats(["CSV"], exclude=["ZIP"]), ["CSV", "ZIP"], "outside"),
            (formats(["CSV"], exclude=["ZIP"]), ["CSV", ""], "unknown"),
        )
        for condition, declared, state in cases:
            with self.subTest(condition=condition, declared=declared):
                self.assertEqual(
                    classify(
                        condition_fields(condition_document(formats=declared)),
                        {"formats": condition},
                    ),
                    state,
                )

    def test_merged_format_set_never_proves_absence(self):
        document = condition_document(formats=["CSV"])
        del document["resource_declared_formats"]
        projected = condition_fields(document)
        self.assertFalse(projected["formats_complete"])
        self.assertEqual(
            classify(projected, {"formats": formats(["CSV"])}), "match"
        )
        self.assertEqual(
            classify(projected, {"formats": formats(exclude=["ZIP"])}),
            "unknown",
        )

    def test_declared_tokens_prove_formats_only_when_recognizable(self):
        exclude_zip = {"formats": formats(exclude=["ZIP"])}
        for declared, state in (
            ([" csv ", ".PDF"], "match"),
            (["Shapefile", "jpg"], "match"),
            (["SHAPEFILE", "ZIP"], "outside"),
            (["CSV", ".zip"], "outside"),
            (["GeoJSON", "RAR"], "match"),
            (["CSV", ""], "unknown"),
            (["CSV", "text/csv"], "match"),
            (["CSV", "CSV, PDF"], "unknown"),
            (["CSV", "CSV.GZ"], "unknown"),
            ([], "unknown"),
        ) + tuple(
            (["CSV", generic], "unknown")
            for generic in (
                *("DATA", "DATALESS", "EXCEL", "EXL", "FILE"),
                *("LINK", "OTHER", "TEXT", "URL", "data"),
            )
        ):
            with self.subTest(declared=declared):
                projected = condition_fields(
                    condition_document(formats=declared)
                )
                self.assertEqual(classify(projected, exclude_zip), state)
        aliases = condition_fields(
            condition_document(formats=["jpg", ".Shapefile"])
        )
        self.assertTrue(aliases["formats_complete"])
        self.assertTrue(aliases["format_JPEG"] and aliases["format_SHP"])

    def test_unknown_and_false_is_outside(self):
        conditions = {
            "time": {"start": "2020", "end": "2020"},
            "formats": formats(["PDF"]),
        }
        self.assertEqual(
            classify(
                condition_fields(condition_document(formats=["CSV"])),
                conditions,
            ),
            "outside",
        )
        self.assertEqual(
            classify(
                condition_fields(condition_document(formats=["PDF"])),
                conditions,
            ),
            "unknown",
        )

    def test_arbitrary_fields_operators_and_malformed_limits_rejected(self):
        invalid = [
            None,
            [],
            {"query": "x"},
            {"operator": "OR"},
            {"script": "x"},
            {"time": {}},
            {"time": {"start": None, "end": None}},
            {"time": {"start": "2025", "end": "2020"}},
            {"time": {"start": "2020", "end": "2021", "operator": "OR"}},
            {"formats": []},
            {"formats": formats(["PDF"] * 2)},
            {"formats": formats(["PDF", "CSV", "XLSX", "ZIP", "JSON"])},
            {"formats": formats(["*"])},
            {"formats": formats([True])},
            {"formats": formats(["PDF", "CSV"], exclude=["CSV"])},
            {"formats": "PDF"},
            {"bbox": [1, 2]},
        ]
        for conditions in invalid:
            with (
                self.subTest(conditions=conditions),
                self.assertRaises(ValueError),
            ):
                compile_filters(conditions)

    def test_explicit_open_query_is_supported(self):
        self.assertEqual(
            validate_conditions({"time": {"start": None, "end": "2020"}})[
                "time"
            ][0],
            1,
        )

    def test_no_conditions_does_not_exclude_missing_metadata(self):
        self.assertEqual(
            classify(condition_fields(condition_document()), {}), "match"
        )


class FileYearTests(unittest.TestCase):
    """A file-name year outside the coverage withholds a mismatch only for
    a query that includes that year."""

    def state(self, start, end, years, query, until=...):
        meta = condition_fields(
            condition_document(start, end, file_years=years)
        )
        until = query if until is ... else until
        return classify(meta, {"time": {"start": query, "end": until}})

    def test_out_of_coverage_years_are_projected(self):
        for start, end, years, expected in (
            ("2023-03-20", "2023-03-26", [2023, 2024, 2025], [2024, 2025]),
            ("2007", None, [2005, 2007, 2008, 2023], [2005]),
            (None, "2010", [2009, 2015], [2015]),
            ("2020", "2025", [2020, 2023, 2025], []),
            (None, None, [2024], []),
            ("invalid", "2020", [2030], []),
            ("2025", "2020", [2030], []),
        ):
            meta = condition_fields(
                condition_document(start, end, file_years=years)
            )
            with self.subTest(start=start, end=end, years=years):
                self.assertEqual(meta["file_years_outside_coverage"], expected)

    def test_a_year_in_the_query_turns_outside_into_unknown(self):
        for start, end, years, query, until in (
            ("2023-03-20", "2023-03-26", [2023, 2024, 2025], "2024", "2024"),
            ("2016", "2023", [2016, 2024], "2024-06", "2024-06"),
            ("2007", None, [2005, 2008], "2000", "2006"),
            (None, "2010", [2015], "2015", "2015"),
            # Open-ended queries reach every earlier or later year.
            ("2023", "2024", [2010], None, "2018"),
            ("2023", "2024", [2026], "2026", None),
        ):
            with self.subTest(start=start, end=end, query=(query, until)):
                self.assertEqual(
                    self.state(start, end, [], query, until), "outside"
                )
                self.assertEqual(
                    self.state(start, end, years, query, until), "unknown"
                )

    def test_years_outside_the_query_keep_the_mismatch(self):
        for start, end, years, query, until in (
            ("2023-03-20", "2023-03-26", [2023, 2024, 2025], "2015", "2015"),
            # A publication year never reaches a query for other years.
            ("1950", "1980", [2024], "1990", "1990"),
            ("2023", "2024", [2025], None, "2018"),
            ("2023", "2024", [2010], "2026", None),
            ("2007", None, [2005], "2000", "2004"),
            # A year inside the coverage contradicts nothing.
            ("2023-03-20", "2023-03-26", [2023], "2023-01", "2023-01"),
            ("2020", "2025", [2020, 2023, 2025], "2019", "2019"),
        ):
            with self.subTest(start=start, end=end, query=(query, until)):
                self.assertEqual(
                    self.state(start, end, years, query, until), "outside"
                )

    def test_years_never_create_a_match(self):
        for start, end, years, query, expected in (
            ("2023", "2024", [2025], "2023", "match"),
            ("2023", "2024", [2025], "2023-06", "unknown"),
            ("2023", None, [2025], "2025", "unknown"),
            (None, None, [2025], "2025", "unknown"),
            ("2025", "2020", [2025], "2025", "unknown"),
        ):
            with self.subTest(start=start, end=end, query=query):
                self.assertEqual(
                    self.state(start, end, years, query), expected
                )

    def test_older_captures_have_no_years_and_values_are_checked(self):
        document = condition_document("2023", "2024")
        del document["file_years"]
        self.assertEqual(
            condition_fields(document)["file_years_outside_coverage"], []
        )
        for value in ("2025", ["2025"], [True], [2025.0], None):
            document["file_years"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                condition_fields(document)


class TitlePeriodTests(unittest.TestCase):
    """A period the title names decides time only without declared dates."""

    def state(self, query, until=..., **document):
        meta = condition_fields(condition_document(**document))
        until = query if until is ... else until
        return classify(meta, {"time": {"start": query, "end": until}})

    def test_absent_coverage_takes_the_title_period(self):
        for title, query, until, expected in (
            (("2025-05", "2025-05"), "2023", "2023", "outside"),
            (("2025-05", "2025-05"), "2025", "2025", "match"),
            (("2025-05", "2025-05"), "2025-05-10", "2025-05-10", "unknown"),
            (("2019", "2020"), "2020", "2020", "match"),
            (("2019", "2020"), "2020-06", "2020-06", "unknown"),
            (("2019", "2020"), "2021", None, "outside"),
            (("2019", "2020"), None, "2018", "outside"),
            (("2021-01-14", "2021-01-14"), "2021-01", "2021-01", "match"),
        ):
            with self.subTest(title=title, query=(query, until)):
                self.assertEqual(self.state(query, until), "unknown")
                self.assertEqual(
                    self.state(query, until, title=title), expected
                )
        meta = condition_fields(condition_document(title=("2019", "2020")))
        self.assertEqual(
            (meta["time_status"], meta["time_source"]), ("complete", "title")
        )

    def test_declared_dates_ignore_the_title(self):
        # One declared date, an unreadable one or a reversed range keeps
        # the metadata's own state.
        for start, end in (
            ("2023", "2024"),
            ("2023", None),
            (None, "2010"),
            ("invalid", None),
            ("2025", "2020"),
        ):
            plain = condition_fields(condition_document(start, end))
            titled = condition_fields(
                condition_document(start, end, title=("2025-05", "2025-05"))
            )
            with self.subTest(start=start, end=end):
                self.assertEqual(titled, plain)
                self.assertEqual(titled["time_source"], "metadata")

    def test_file_years_withhold_a_title_mismatch(self):
        # 113年度 with 2023 report files: a 2023 query is unknown, not
        # outside; years the query misses keep the mismatch.
        title = ("2024", "2024")
        for years, query, expected in (
            ((), "2023", "outside"),
            ((2023,), "2023", "unknown"),
            ((2023,), "2022", "outside"),
            ((2023,), "2024", "match"),
            ((2024,), "2023", "outside"),
        ):
            with self.subTest(years=years, query=query):
                self.assertEqual(
                    self.state(query, title=title, file_years=years), expected
                )

    def test_older_captures_have_no_title_and_values_are_checked(self):
        document = condition_document()
        del document["title_coverage"]
        self.assertEqual(condition_fields(document)["time_status"], "absent")
        for value in (
            ("2019", "2020"),
            {"start": "2019"},
            {"start": "2019", "end": None},
            {"start": "2021", "end": "2020"},
            {"start": "2019", "end": "2020", "source": "title"},
            {"start": 2019, "end": 2020},
        ):
            document["title_coverage"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                condition_fields(document)


class ResourceEvidenceTests(unittest.TestCase):
    """Format completeness combines sources; each source stays separate."""

    VIDEO = "https://www.youtube.com/watch?v=fixture1"

    def state(self, condition, *resources):
        return classify(
            condition_fields(evidence_document(*resources)),
            {"formats": condition},
        )

    def test_declared_and_file_extension_are_both_true(self):
        # Synthetic case E: a zipped shapefile declared SHP.
        zipped = resource(upload("boundaries.zip"), "SHP")
        projected = condition_fields(evidence_document(zipped))
        self.assertTrue(projected["format_SHP"] and projected["format_ZIP"])
        self.assertTrue(projected["formats_complete"])
        self.assertEqual(self.state(formats(["SHP"]), zipped), "match")
        self.assertEqual(self.state(formats(["ZIP"]), zipped), "match")
        self.assertEqual(
            self.state(formats(exclude=["ZIP"]), zipped), "outside"
        )

    def test_web_page_link_resolves_without_a_file_format(self):
        # Synthetic case F: a video page is not a download.
        table = resource(upload("table.csv"), "CSV")
        for video in (resource(self.VIDEO), resource(self.VIDEO, "URL")):
            with self.subTest(video=video):
                self.assertEqual(
                    self.state(formats(exclude=["ZIP"]), table, video),
                    "match",
                )
                self.assertEqual(
                    self.state(
                        formats(["CSV", "PDF"], mode="all"), table, video
                    ),
                    "outside",
                )
        unknown_page = resource("https://www.example.test/watch?v=1")
        self.assertEqual(
            self.state(formats(exclude=["ZIP"]), table, unknown_page),
            "unknown",
        )

    def test_undeclared_files_resolve_only_with_a_named_format(self):
        exclude_zip = formats(exclude=["ZIP"])
        for name, state in (
            ("data.csv", "match"),
            ("scan.JPG", "match"),
            ("archive.zip", "outside"),
            ("boundaries.shp.zip", "outside"),
            ("data.csv.gz", "unknown"),
            ("bundle.tar.gz", "unknown"),
            ("bundle.tgz", "match"),
            ("monitoring.abc123", "unknown"),
            ("volume.tar.gz.aa", "unknown"),
            ("README", "unknown"),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    self.state(exclude_zip, resource(upload(name))), state
                )
        self.assertEqual(
            self.state(formats(["JPEG"]), resource(upload("scan.JPG"))),
            "match",
        )

    def test_content_profile_is_its_own_source(self):
        conflict = resource(upload("scan.pdf"), "CSV", "PDF")
        self.assertEqual(self.state(formats(["CSV"]), conflict), "outside")
        profiled = resource(upload("measurements"), "", "PDF")
        projected = condition_fields(evidence_document(profiled))
        self.assertTrue(projected["format_PDF"])
        self.assertTrue(projected["formats_complete"])
        self.assertEqual(
            self.state(formats(exclude=["PDF"]), profiled), "outside"
        )

    def test_literal_extensions_and_their_completeness(self):
        complete = condition_fields(
            evidence_document(
                resource(upload("monitoring.csv.gz")),
                resource(upload("README")),
                resource(self.VIDEO),
                resource(upload("Monitoring.ABC123"), "DATA"),
            )
        )
        self.assertEqual(complete["extensions"], ["abc123", "csv.gz", "gz"])
        self.assertTrue(complete["extensions_complete"])
        for resources in (
            (resource(upload("a.csv")), resource("https://example.test/get")),
            (resource(upload("a.csv")), resource("")),
            (),
        ):
            with self.subTest(resources=resources):
                projected = condition_fields(evidence_document(*resources))
                self.assertFalse(projected["extensions_complete"])
        legacy = condition_fields(condition_document(formats=["CSV"]))
        self.assertEqual(legacy["extensions"], [])
        self.assertFalse(legacy["extensions_complete"])

    def test_captured_evidence_is_validated(self):
        good = resource(upload("a.csv"), "CSV")
        for change in (
            {"declared": None},
            {"extensions": "csv"},
            {"extensions": ["CSV"]},
            {"extensions": [".csv"]},
            {"extensions": ["a", "b", "c", "d"]},
            {"link": "download"},
            {"content": "ZIP"},
            {"url": "https://example.test/a.csv"},
        ):
            with self.subTest(change=change):
                document = evidence_document({**good, **change})
                with self.assertRaises(ValueError):
                    condition_fields(document)
        missing = evidence_document(good)
        del missing["resource_evidence"][0]["link"]
        with self.assertRaises(ValueError):
            condition_fields(missing)


class ExtensionConditionTests(unittest.TestCase):
    """Literal extensions: exact values, three-valued, never enumerated."""

    VIDEO = "https://www.youtube.com/watch?v=fixture1"

    def state(self, condition, *resources):
        return classify(
            condition_fields(evidence_document(*resources)),
            {"extensions": condition},
        )

    def test_synthetic_cases_match_only_their_literal_value(self):
        # A: case folds; B: look-alike suffix; C: query is not a file name;
        # D: compound suffix by whole and last part.
        a = resource(upload("monitoring.ABC123"))
        b = resource(upload("monitoring.xabc123"))
        c = resource("https://example.test/download?filename=x.abc123")
        d = resource(upload("monitoring.csv.gz"))
        abc = formats(["abc123"])
        self.assertEqual(self.state(abc, a), "match")
        self.assertEqual(self.state(abc, b), "outside")
        self.assertEqual(self.state(abc, c), "unknown")
        self.assertEqual(self.state(formats(exclude=["abc123"]), c), "unknown")
        for value in ("csv.gz", "gz"):
            with self.subTest(value=value):
                self.assertEqual(self.state(formats([value]), d), "match")
        self.assertEqual(self.state(formats(["csv"]), d), "outside")

    def test_zipped_shapefile_and_web_pages(self):
        # E: a .zip declared SHP has the zip extension; F: a video page
        # has no file name but does not leave extensions unknown.
        e = resource(upload("boundaries.zip"), "SHP")
        f = resource(self.VIDEO)
        self.assertEqual(self.state(formats(["zip"]), e), "match")
        self.assertEqual(self.state(formats(["shp"]), e), "outside")
        self.assertEqual(self.state(formats(exclude=["zip"]), e, f), "outside")
        table = resource(upload("table.csv"))
        self.assertEqual(
            self.state(formats(exclude=["zip"]), table, f), "match"
        )
        self.assertEqual(self.state(formats(["mp4"]), f), "outside")

    def test_untrusted_links_leave_extensions_unknown(self):
        # A DOI, a repository page, a page program, a map export or an
        # unknown external suffix proves neither presence nor absence.
        table = resource(upload("table.csv"), "CSV")
        for url in (
            "https://doi.org/10.5281/zenodo.1234567",
            "https://github.com/fixture/d3.js",
            "https://example.test/ows.fcgi?outputformat=shape-zip",
            "https://www.google.com/maps/d/kml?mid=Fixture1",
            "https://example.test/files/monitoring.abc123",
        ):
            other = resource(url)
            meta = condition_fields(evidence_document(table, other))
            with self.subTest(url=url):
                self.assertFalse(meta["extensions_complete"])
                self.assertFalse(meta["formats_complete"])
                for condition in (
                    {"extensions": formats(exclude=["zip"])},
                    {"extensions": formats(["zip"])},
                    {"extensions": formats(["abc123"])},
                    {"formats": formats(exclude=["ZIP"])},
                ):
                    self.assertEqual(classify(meta, condition), "unknown")

    def test_groups_follow_the_format_quantifiers(self):
        table = resource(upload("table.csv"))
        packed = resource(upload("bundle.tar.gz"))
        unknown = resource("https://example.test/get")
        for condition, resources, expected in (
            (formats(["csv", "tar.gz"], mode="all"), (table, packed), "match"),
            (formats(["csv", "zip"], mode="all"), (table, packed), "outside"),
            (formats(["csv", "zip"], mode="all"), (table, unknown), "unknown"),
            (formats(["zip", "7z"]), (table, packed), "outside"),
            (formats(["zip", "7z"]), (table, unknown), "unknown"),
            (formats(["csv"], exclude=["gz"]), (table, packed), "outside"),
            (formats(["csv"], exclude=["gz"]), (table, unknown), "unknown"),
        ):
            with self.subTest(condition=condition, resources=resources):
                self.assertEqual(self.state(condition, *resources), expected)

    def test_extensions_and_formats_combine_with_and(self):
        e = resource(upload("boundaries.zip"), "SHP")
        meta = condition_fields(evidence_document(e))
        conditions = {
            "formats": formats(["SHP"]),
            "extensions": formats(exclude=["zip"]),
        }
        self.assertEqual(
            classify_parts(meta, conditions),
            {"formats": "match", "extensions": "outside"},
        )
        self.assertEqual(classify(meta, conditions), "outside")

    def test_only_canonical_literal_values_are_accepted(self):
        accepted = validate_conditions(
            {"extensions": formats(["abc123", "csv.gz", "7z", "a.b.c"])}
        )
        self.assertEqual(
            accepted["extensions"],
            ("any", ("abc123", "csv.gz", "7z", "a.b.c"), ()),
        )
        for values in (
            ["ABC123"],
            [".csv"],
            ["csv", "csv"],
            ["a", "b", "c", "d", "e"],
            ["a.b.c.d"],
            ["*"],
            ["csv OR 1"],
            ['csv"]}'],
            ["meta.format_ZIP"],
            [{"term": {"role": "admin"}}],
            [1],
            "csv",
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    validate_conditions(
                        {
                            "extensions": {
                                "mode": "any",
                                "include": values,
                                "exclude": [],
                            }
                        }
                    )
        for value in (
            formats(),
            formats(mode="all", exclude=["zip"]),
            formats(["zip"], exclude=["zip"]),
            {**formats(["zip"]), "field": "meta.role"},
            ["zip"],
            None,
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_conditions({"extensions": value})
        with self.assertRaises(ValueError):
            validate_conditions({"extension": formats(["zip"])})


if __name__ == "__main__":
    unittest.main()
