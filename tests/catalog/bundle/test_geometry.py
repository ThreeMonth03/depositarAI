"""Check publisher shapes, fallback boxes and area membership."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from depositarai.catalog import geometry, regions, spatial
from depositarai.catalog import metadata as catalog_metadata
from depositarai.catalog.build import (
    builder,
)
from depositarai.catalog.bundle import CatalogBundle
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)


class CatalogBundleTests(BundleFixture):
    def test_extents_bind_global_geometry_with_known_provenance(self):
        first = _dataset(UUID_1, "one")
        first["title"] = "司馬庫斯氣候紀錄"
        first["spatial"] = json.dumps(
            {"type": "Point", "coordinates": [139.7, 35.6]}
        )
        second = _dataset(UUID_2, "two")
        second["title"] = first["title"]
        second.pop("spatial")
        second.pop("x_min")
        source = self.write_jsonl([first, second])
        info = builder.build_bundle(source, self.output)
        bundle = CatalogBundle.load(
            info["bundle_path"],
            expected_manifest_sha256=info["manifest_sha256"],
        )
        original = bundle.condition_metadata[UUID_1]["extent"]
        inferred = bundle.condition_metadata[UUID_2]["extent"]
        self.assertEqual(
            {
                "provenance": "geometry",
                "shape": {"type": "Point", "coordinates": (139.7, 35.6)},
                "codes": (),
            },
            original,
        )
        self.assertEqual(
            {"provenance": "inferred_region", "codes": ("10004120",)}, inferred
        )

    def test_an_invalid_publisher_box_clears_every_coordinate(self):
        for change in (
            {"x_min": "bad", "x_max": None},
            {"y_min": "nan"},
            {"x_min": 123},
            {"y_max": 20},
        ):
            with self.subTest(change=change):
                package = {**_dataset(), **change}
                _, _, clean = catalog_metadata.clean_package(package, {})
                self.assertEqual(
                    clean["bbox"],
                    {
                        "status": "invalid",
                        "x_min": None,
                        "y_min": None,
                        "x_max": None,
                        "y_max": None,
                    },
                )

    def test_publisher_box_fallback_and_spatial_quality_flags(self):
        package = _dataset()
        package.update(x_min=121.28, x_max=121.31, y_min=24.55, y_max=24.59)
        package["spatial"] = {"type": "Point", "coordinates": [999, 0]}
        info = builder.build_bundle(self.write_jsonl([package]), self.output)
        bundle = CatalogBundle.load(
            info["bundle_path"],
            expected_manifest_sha256=info["manifest_sha256"],
        )
        metadata = bundle.condition_metadata[UUID_1]
        self.assertEqual(("invalid_geometry",), metadata["spatial_issues"])
        extent = metadata["extent"]
        self.assertEqual("bbox_derived", extent["provenance"])
        self.assertEqual("Polygon", extent["shape"]["type"])
        self.assertIn("10004120", extent["codes"])

        package["spatial"] = {"type": "Point", "coordinates": [139, 35]}
        extent, issues = spatial.catalog_extent(package)
        self.assertEqual("geometry", extent["provenance"])
        self.assertEqual(["disjoint_bbox"], issues)

        package.pop("spatial")
        package.update(x_min=-180, x_max=180, y_min=-90, y_max=90)
        extent, issues = spatial.catalog_extent(package)
        self.assertEqual(spatial.UNKNOWN, extent)
        self.assertEqual(["invalid_bbox"], issues)

    def test_membership_work_limit_agrees_at_build_and_load(self):
        shape = {
            "type": "LineString",
            "coordinates": [[121.28, 24.55], [121.31, 24.59]],
        }
        boxed = dict(_dataset(), spatial=shape)
        unboxed = dict(
            _dataset(UUID_2, "unboxed"),
            title="雲林縣河川監測",
            tags=[{"name": "雲林縣"}],
            spatial=shape,
            x_min=None,
        )
        self.assertEqual(shape, geometry.publisher_shape(shape))
        budget = len(shape["coordinates"]) * geometry.VALIDITY_WORK_WEIGHT
        with mock.patch.object(geometry, "GEOMETRY_WORK_BUDGET", budget):
            self.assertEqual(shape, geometry.publisher_shape(shape))
            info = builder.build_bundle(
                self.write_jsonl([boxed, unboxed]), self.output
            )
            self.assertEqual(
                {"fallbacks": 2, "fallback_dataset_ids": [UUID_1, UUID_2]},
                info["geometry_budget"],
            )
            for verified in (True, False):
                with self.subTest(verify_membership=verified):
                    bundle = CatalogBundle.load(
                        info["bundle_path"],
                        expected_manifest_sha256=info["manifest_sha256"],
                        verify_membership=verified,
                    )
                    first = bundle.condition_metadata[UUID_1]
                    second = bundle.condition_metadata[UUID_2]
                    self.assertEqual(
                        ("invalid_geometry",), first["spatial_issues"]
                    )
                    self.assertEqual(
                        "bbox_derived", first["extent"]["provenance"]
                    )
                    self.assertEqual(
                        ("invalid_geometry",), second["spatial_issues"]
                    )
                    self.assertEqual(spatial.UNKNOWN, second["extent"])
                    self.assertEqual("10009", second["inferred_county"])

    def test_boundary_codes_cover_all_gazetteer_names(self):
        areas, _ = regions._gazetteer()
        table = spatial.areas()
        missing = set(areas) - table.keys()
        self.assertEqual(14, len(missing))
        for code in missing:
            county, _, _, name = areas[code]
            current = regions.current_place_code(code)
            self.assertEqual(county, current[:5])
            self.assertEqual(name, table[current][0])

    def test_overlapping_parts_and_antimeridian_rings_are_dropped(self):
        shapes = (
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [[[120, 23], [122, 23], [122, 25], [120, 25], [120, 23]]],
                    [[[121, 24], [123, 24], [123, 26], [121, 26], [121, 24]]],
                ],
            },
            {
                "type": "Polygon",
                "coordinates": [
                    [[179, 20], [-179, 20], [-179, 26], [179, 26], [179, 20]],
                ],
            },
        )
        for shape in shapes:
            with self.subTest(shape=shape):
                source = {**_dataset(), "spatial": shape, "x_min": None}
                counters = {}
                _, _, corpus = catalog_metadata.normalize_package(
                    source, counters
                )
                self.assertEqual({"provenance": "unknown"}, corpus["extent"])
                self.assertEqual(1, counters["extent_invalid_geometry"])

    def test_invalid_publisher_shape_does_not_use_inferred_region(self):
        source = _dataset()
        source["title"] = "司馬庫斯流量觀測"
        source.pop("x_min")
        source["spatial"] = {
            "type": "Polygon",
            "coordinates": [[[1, 1], [4, 4], [1, 4], [4, 1], [1, 1]]],
        }
        counters = {}
        _, _, corpus = catalog_metadata.normalize_package(source, counters)
        self.assertTrue(corpus["inferred_regions"])
        self.assertEqual({"provenance": "unknown"}, corpus["extent"])
        self.assertEqual(1, counters["extent_invalid_geometry"])


class AreaMembershipTests(unittest.TestCase):
    def test_datong_point_keeps_its_full_resolution_membership(self):
        point = {"type": "Point", "coordinates": [121.426167, 24.3816479]}
        extent, invalid = spatial.dataset_extent(point, ())
        self.assertFalse(invalid)
        self.assertIn("10002110", extent["codes"])

    def test_membership_command_requires_the_complete_snapshot(self):
        from scripts.data import check_area_membership

        for geometries, lost, options, message in (
            (700, 0, [], "^0$"),
            (699, 0, [], "Expected 700 geometries"),
            (699, 0, ["--geometries", "699"], "^0$"),
            (700, 1, [], "lose memberships"),
        ):
            with (
                self.subTest(geometries=geometries, options=options),
                mock.patch.object(
                    check_area_membership,
                    "compare_memberships",
                    return_value={"geometries": geometries, "lost": lost},
                ),
                mock.patch.object(
                    sys, "argv", ["check", "snapshot", "towns", *options]
                ),
                mock.patch("builtins.print"),
            ):
                self.assertRegex(str(check_area_membership.main()), message)

    def test_membership_comparison_counts_budget_fallbacks_separately(self):
        from scripts.data import check_area_membership

        point = {"type": "Point", "coordinates": [121.30, 24.57]}
        line = {
            "type": "LineString",
            "coordinates": [[121.28, 24.55], [121.31, 24.59]],
        }
        packages = [
            {"spatial": point},
            {
                "spatial": line,
                "x_min": 121.28,
                "y_min": 24.55,
                "x_max": 121.31,
                "y_max": 24.59,
            },
            {"spatial": line},
        ]
        budget, _ = spatial.publisher_work(point)
        full_memberships = mock.Mock(return_value={"10004120"})
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(geometry, "GEOMETRY_WORK_BUDGET", budget),
            mock.patch.object(
                check_area_membership,
                "_full_boundary_memberships",
                return_value=full_memberships,
            ),
        ):
            snapshot = Path(temp) / "snapshot.jsonl"
            snapshot.write_text(
                "".join(json.dumps(package) + "\n" for package in packages),
                encoding="utf-8",
            )
            self.assertEqual(line, geometry.publisher_shape(line))
            counts = check_area_membership.compare_memberships(
                snapshot, Path("town.zip")
            )

        full_memberships.assert_called_once_with(point)
        self.assertEqual(
            {
                "geometries": 1,
                "full_memberships": 1,
                "lost": 0,
                "extra": 0,
                "budget_fallbacks": 2,
            },
            counts,
        )
