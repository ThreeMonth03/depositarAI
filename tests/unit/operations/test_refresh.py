"""Metadata comparison and cache status shared with the k3s refresh."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import pytest

from search.operations import lifecycle, refresh_policy
from search.operations.metadata import retention, sync
from search.operations.state import locked_state
from tests.unit.deployment.test_composition import product
from tests.unit.operations.metadata.fixtures import keyset_page
from tests.unit.operations.test_lifecycle import dataset

pytestmark = pytest.mark.unit


class RefreshTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = replace(product(), state_root=root / "product")
        with locked_state(self.config, create=True):
            pass
        self.cache = self.config.state_root / "cache"
        self.cache.mkdir(mode=0o700)

    def sync(self, rows, *, baseline=None):
        def fetch(after_id, size, _deadline):
            return keyset_page(rows, after_id, size)

        return sync.sync(self.cache, baseline=baseline, fetch=fetch)

    def review(self, report):
        return refresh_policy.review(
            report["diff"],
            refresh_policy.DEFAULT_MAX_MISSING,
            refresh_policy.DEFAULT_MAX_CHANGED,
        )

    def compare(self, before, after):
        original = self.sync(before)
        baseline = Path(original["bundle_path"]), original["manifest_sha256"]
        return original, self.sync(after, baseline=baseline)

    def test_equivalent_polygon_rotation_does_not_trip_change_limit(self):
        ring = [
            [121.5, 25.05],
            [121.501, 25.05],
            [121.501, 25.051],
            [121.5, 25.05],
        ]
        rotated = ring[1:-1] + ring[:2]
        rows = [
            {
                **dataset(),
                "id": f"00000000-0000-4000-8000-{number:012d}",
                "name": f"area-fixture-{number}",
                "spatial": {"type": "Polygon", "coordinates": [ring]},
            }
            for number in range(201)
        ]
        _, report = self.compare(
            rows,
            [
                {
                    **row,
                    "spatial": {"type": "Polygon", "coordinates": [rotated]},
                }
                for row in rows
            ],
        )
        decision, _, diff = self.review(report)
        self.assertEqual(("unchanged", 0), (decision, diff["changed"]))

    def test_refresh_detects_a_move_with_no_search_text_change(self):
        row = {
            **dataset(),
            "spatial": {"type": "Point", "coordinates": [121, 25]},
        }
        moved = {"coordinates": [139.7, 35.6], "type": "Point"}
        original, report = self.compare([row], [{**row, "spatial": moved}])
        decision, _, diff = self.review(report)
        self.assertEqual("changed", decision)
        self.assertEqual({"added": 0, "missing": 0, "changed": 1}, diff)
        self.assertNotEqual(original["bundle_id"], report["bundle_id"])

    def test_full_metadata_store_reports_capacity(self):
        self.sync([dataset()])
        runs = self.cache / "runs"
        for index in range(sync.MAX_RUNS - 1):
            (runs / f"{index:032x}").mkdir(mode=0o700)

        expected = {"count": sync.MAX_RUNS, "limit": sync.MAX_RUNS}
        with locked_state(self.config) as store:
            self.assertEqual(expected, retention.summary(store))
        self.assertEqual(
            expected, lifecycle.status(self.config)["metadata_runs"]
        )
