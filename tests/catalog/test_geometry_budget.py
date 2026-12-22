"""Test the checkout-only catalog geometry budget diagnostic."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from search.catalog import geometry_budget, geometry_limits, spatial

pytestmark = pytest.mark.unit


class GeometryBudgetTests(unittest.TestCase):
    def test_snapshot_report_includes_shapes_above_the_budget(self):
        count = geometry_limits.MAX_GEOMETRY_PARTS + 1
        ordinary = {
            "type": "Polygon",
            "coordinates": [
                [
                    [121.28, 24.55],
                    [121.31, 24.55],
                    [121.28, 24.59],
                    [121.28, 24.55],
                ]
            ],
        }
        units, exhausted = spatial.publisher_work(ordinary)
        invalid_units = 12 * spatial.VALIDITY_WORK_WEIGHT
        self.assertFalse(exhausted)
        self.assertGreater(units, invalid_units)
        records = [
            {
                "spatial": {
                    "type": "MultiPoint",
                    "coordinates": [[0, 0]] * count,
                }
            },
            {
                "spatial": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0]] * 4] * 3,
                }
            },
            {"spatial": ordinary},
            {"spatial": ""},
            {"spatial": "invalid"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "snapshot.jsonl"
            snapshot.write_text(
                "".join(json.dumps(row) + "\n" for row in records),
                encoding="utf-8",
            )
            report = geometry_budget.check_geometry_budget(str(snapshot))
            with patch.object(spatial, "GEOMETRY_WORK_BUDGET", 0):
                capped = geometry_budget.check_geometry_budget(str(snapshot))
                uncapped = geometry_budget.check_geometry_budget(
                    str(snapshot), uncapped=True
                )
            with (
                patch("sys.argv", ["geometry_budget", str(snapshot)]),
                patch("builtins.print"),
            ):
                self.assertEqual(1, geometry_budget.main())
        self.assertEqual(2, capped["work_over_budget"])
        self.assertEqual(3, capped["over_budget"])
        self.assertEqual(3, uncapped["over_budget"])
        self.assertEqual(
            {
                "max": units,
                "top_10": [units, invalid_units],
                "p99": units,
                "budget": 0,
                "headroom": 0,
            },
            uncapped["weighted_work"],
        )
        self.assertLess(capped["weighted_work"]["max"], units)
        budget = spatial.GEOMETRY_WORK_BUDGET
        self.assertEqual(
            {
                "max_parts": count,
                "max_holes": 2,
                "max_positions": count,
                "weighted_work": {
                    "max": units,
                    "top_10": [units, invalid_units],
                    "p99": units,
                    "budget": budget,
                    "headroom": budget / units,
                },
                "over_budget": 1,
                "work_over_budget": 0,
                "unmeasurable": 1,
            },
            report,
        )
