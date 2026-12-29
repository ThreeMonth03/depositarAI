"""Production metadata cache tests: real bundles, fake transport, no
services."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations import refresh_policy
from depositarai.operations.metadata_sync import comparison
from tests.metadata_sync.sync_fixture import SyncFixture, dataset


class ComparisonTests(SyncFixture):
    def test_other_entries_and_file_advice(self):
        self.rows = [
            dataset(
                n,
                title="臺北市北投區的溫泉",
                notes="這份資料記錄河川的水溫。",
                organization={"title": "Rain Lab"},
                data_type=["structured"],
                language=["zho"],
                license_id="cc-by",
                license_title="CC-BY 4.0",
                resources=[{"name": "data.csv", "format": "CSV"}],
                x_min=2,
                y_min=48,
                x_max=3,
                y_max=49,
            )
            for n in range(1, 11)
        ]
        baseline = self.baseline(self.sync())
        for row in self.rows:
            row.update(
                organization={},
                data_type=[],
                language=[],
                license_id="",
                license_title="",
                resources=[],
                x_min=None,
                y_min=None,
                x_max=None,
                y_max=None,
            )
        losses = self.sync(baseline=baseline)["diff"]["lost_entries"]
        self.assertEqual(
            set(losses),
            {
                "publisher",
                "data_type",
                "language",
                "licence",
                "formats",
                "place",
            },
        )
        files = {"stopped_by": "reader_failed"}
        advice = refresh_policy.next_step(
            {"files": files, "lost_entries": losses}
        )
        self.assertEqual("files_reader_failed", advice["reason"])
        self.assertIn("couldn't read the files", advice["next_step"])
        self.assertIn("language 10/10", advice["next_step"])

    def test_losses_use_only_shared_ids_and_both_limits(self):
        self.rows = [
            dataset(n, title="Rain 2020", start_time="2020", notes="Details")
            for n in range(1, 1002)
        ]
        baseline = self.baseline(self.sync())
        for row in self.rows[:10]:
            row.pop("start_time")
        for row in self.rows[:9]:
            row["notes"] = ""
        self.rows[-1] = dataset(1002, notes="")
        diff = self.sync(baseline=baseline)["diff"]
        self.assertEqual(
            {
                "time": {
                    "count": 10,
                    "shared": 1000,
                    "examples": [row["id"] for row in self.rows[:3]],
                }
            },
            diff["lost_entries"],
        )
        self.rows.insert(-1, dataset(1001, start_time="2020"))
        diff = self.sync(baseline=baseline)["diff"]
        self.assertNotIn("lost_entries", diff)

    def test_the_warning_never_stops_the_comparison(self):
        self.rows = [dataset(n, start_time="2020") for n in range(1, 11)]
        old = self.sync()
        for row in self.rows:
            row.pop("start_time")
        new = self.sync()
        before, after = (
            CatalogBundle.load(
                Path(report["bundle_path"]),
                expected_manifest_sha256=report["manifest_sha256"],
                retain_display=True,
            )
            for report in (old, new)
        )
        self.assertEqual(
            {"time"}, set(comparison.compare(before, after)["lost_entries"])
        )
        # Another recipe reads the same record differently, and not every
        # caller loads the texts of the cards.
        for other in (
            replace(before, recipe_version=before.recipe_version - 1),
            replace(before, display={}),
        ):
            diff = comparison.compare(other, after)
            self.assertNotIn("lost_entries", diff)
            self.assertEqual(10, len(diff["changed"]))
        # Without these texts there is nothing to warn of.
        with self.assertNoLogs(level="WARNING"):
            comparison.compare(replace(before, display={}), after)
        with mock.patch.object(comparison, "description_items") as items:
            diff = comparison.compare(before, replace(after, display={}))
            self.assertNotIn("lost_entries", diff)
            items.assert_not_called()
        with (
            mock.patch.object(
                comparison, "description_items", side_effect=KeyError("secret")
            ),
            self.assertLogs(level="WARNING") as logs,
        ):
            diff = comparison.compare(before, after)
        self.assertNotIn("lost_entries", diff)
        self.assertEqual(10, len(diff["changed"]))
        self.assertIn("KeyError", logs.output[0])
        self.assertNotIn("secret", logs.output[0])

    def test_new_and_changed_datasets_are_classified_by_id(self):
        first = self.sync()
        # A rename keeps the UUID, so it is a change, not a removal plus an
        # addition.
        self.rows = [
            dataset(name="renamed-dataset", title="Renamed"),
            dataset(2),
            dataset(3),
        ]
        report = self.sync(baseline=self.baseline(first))
        diff = report["diff"]
        self.assertEqual("review_required", diff["status"])
        self.assertEqual([dataset(3)["id"]], diff["added"])
        self.assertEqual([], diff["missing"])
        self.assertEqual(
            [dataset()["id"]], [row["dataset_id"] for row in diff["changed"]]
        )
        change = diff["changed"][0]
        self.assertIn("title", change["fields"])
        self.assertNotEqual(change["before_sha256"], change["after_sha256"])
        self.assertFalse(diff["same_bundle"])
        self.assertEqual(1, diff["unchanged_count"])
        self.assertFalse(report["promotion_allowed"])

    def test_review_flags_exactly_a_tenth_missing_but_only_more_than_double(
        self,
    ):
        self.rows = [dataset(n) for n in range(1, 11)]
        baseline = self.baseline(self.sync())
        self.rows.pop()
        diff = self.sync(baseline=baseline)["diff"]
        self.assertIn(
            "at_least_ten_percent_of_baseline_missing", diff["review_reasons"]
        )

        self.rows = [dataset(n) for n in range(1, 21)]
        for size, expected in ((20, "changed"), (21, "paused")):
            with self.subTest(size=size):
                diff = self.sync(baseline=baseline)["diff"]
                status, _, _ = refresh_policy.review(diff, 20, 200)
                self.assertEqual(expected, status)
            self.rows.append(dataset(size + 1))

    def test_presentation_changes_are_reviewed_once_per_dataset(self):
        file = {
            "id": "00000000-0000-4000-8000-000000000009",
            "name": "samples.csv",
            "format": "CSV",
            "url": "https://example.org/samples.csv",
            "size": 100,
        }
        row = self.rows[0]
        row["resources"] = [file]
        first = self.baseline(self.sync())
        approvals = set()
        for changes in (
            {"size": 120},
            {"size": 121},
            {"created": "2026-01-01"},
            {"last_modified": "2026-02-01"},
            {"id": "00000000-0000-4000-8000-000000000010"},
            {"url": "https://example.org/archive.csv"},
            {"url_type": "upload"},
            {"file_name": "samples_2025.csv"},
            {"edition": "2"},
            {"original_url": "https://example.org/old.csv"},
            {"ckan_url": "https://example.org/data.csv"},
            {"cache_url": "https://example.org/cached.csv"},
            {"size": 120, "created": "2026-01-01"},
        ):
            with self.subTest(changes=changes):
                row["resources"] = [{**file, **changes}]
                diff = self.sync(baseline=first)["diff"]
                status, _, counts = refresh_policy.review(diff, 0, 1)
                self.assertEqual((status, counts["changed"]), ("changed", 1))
                [entry] = diff["changed"]
                self.assertEqual(entry["dataset_id"], row["id"])
                self.assertNotIn(entry["after_state"], approvals)
                approvals.add(entry["after_state"])

    def test_display_and_public_keys_use_only_accepted_values(self):
        row = self.rows[0]
        row["resources"] = [{"name": "samples.csv", "size": 100}]
        first = self.baseline(self.sync())
        for field, value in (
            ("version", "2"),
            ("doi", "10.1234/samples"),
            ("ark", "ark:/12345/samples"),
        ):
            with self.subTest(field=field):
                row[field] = value
                diff = self.sync(baseline=first)["diff"]
                self.assertEqual(len(diff["changed"]), 1)
                del row[field]

        row["doi"] = "invalid"
        row["resources"][0].update(
            size="100.0", file_name="x" * 513, internal_note="new"
        )
        diff = self.sync(baseline=first)["diff"]
        self.assertEqual(diff["status"], "no_search_change")
        self.assertEqual(diff["unchanged_count"], 2)

    def test_filter_changes_without_document_changes_require_review(self):
        dated = {
            "id": "00000000-0000-4000-8000-000000000009",
            "name": "release-20241001.csv",
            "format": "CSV",
        }
        self.rows[0]["resources"] = [dated]
        file = {"id": "file", "format": "PDF", "url": "https://example.org/a"}
        self.rows[1]["resources"] = [file]
        first = self.sync()
        self.rows[0]["isopen"] = True
        file["url"] += ".pdf"
        diff = self.sync(baseline=self.baseline(first))["diff"]

        self.assertEqual("review_required", diff["status"])
        licence, evidence = diff["changed"]
        self.assertEqual(["licence"], licence["fields"])
        self.assertEqual(
            ["presentation", "resource_evidence"], evidence["fields"]
        )
        for change in (licence, evidence):
            self.assertEqual(change["before_sha256"], change["after_sha256"])

    def test_rotating_a_polygon_is_not_a_change_but_moving_it_is(self):
        ring = [[0, 0], [1, 0], [1, 1], [0, 0]]

        def catalog(points):
            shape = {"type": "Polygon", "coordinates": [points]}
            return SimpleNamespace(
                documents=[
                    {"dataset_id": "a", "depositar_document_sha256": "a" * 64}
                ],
                presentation={},
                display={},
                condition_metadata={"a": {"extent": {"shape": shape}}},
                bundle_id="one",
                recipe_version=1,
                embedding_identity=None,
            )

        before = catalog(ring)
        rotated = catalog([*ring[1:], ring[1]])
        self.assertEqual(comparison.compare(before, rotated)["changed"], [])
        moved = catalog([[0, 0], [2, 0], [1, 1], [0, 0]])
        [change] = comparison.compare(before, moved)["changed"]
        self.assertEqual(change["fields"], ["extent"])

    def test_only_search_changes_count_toward_the_limit(self):
        def catalog(count):
            documents = [
                {"dataset_id": str(n), "depositar_document_sha256": "a" * 64}
                for n in range(201)
            ]
            return SimpleNamespace(
                documents=documents,
                presentation={},
                display={},
                condition_metadata={
                    str(n): {"licence": ("open",) if n < count else ()}
                    for n in range(201)
                },
                bundle_id=str(count),
                recipe_version=1,
                embedding_identity=None,
            )

        before = catalog(0)
        for count, status in ((200, "changed"), (201, "paused")):
            diff = comparison.compare(before, catalog(count))
            result = refresh_policy.review(diff, 20, 200)
            self.assertEqual(status, result[0])
            self.assertEqual(count, result[2]["changed"])
        self.assertEqual("refresh_changed_limit", result[1])

        # An approval covers the same search data in a different key order.
        candidate = catalog(1)
        row = candidate.condition_metadata["0"]
        row["temporal"] = {"start": "2020", "end": "2022"}
        first = comparison.compare(before, candidate)["changed"][0]
        row["temporal"] = {"end": "2022", "start": "2020"}
        second = comparison.compare(before, candidate)["changed"][0]
        self.assertEqual(first["after_state"], second["after_state"])

    def test_resource_remarks_only_language_change_requires_review(self):
        row = self.rows[0]
        row.update(title="流量", notes="", resources=[{"name": "CSV"}])
        first = self.sync()
        row["resources"][0]["remarks"] = "河川測站逐月水位及流量觀測紀錄"
        diff = self.sync(baseline=self.baseline(first))["diff"]
        self.assertEqual("review_required", diff["status"])
        [changed] = diff["changed"]
        self.assertEqual(["inferred_language"], changed["fields"])
        self.assertEqual(changed["before_sha256"], changed["after_sha256"])

    def test_missing_metadata_remains_review_not_confirmed_withdrawal(self):
        first = self.sync()
        self.rows.pop()
        report = self.sync(baseline=self.baseline(first))
        self.assertEqual("review_required", report["diff"]["status"])
        self.assertEqual([dataset(2)["id"]], report["diff"]["missing"])
        self.assertIn(
            "missing_datasets_require_visibility_and_completeness_review",
            report["diff"]["review_reasons"],
        )
        self.assertFalse(report["promotion_allowed"])
        self.assertEqual(
            "complete_online", report["source_observation"]["kind"]
        )
