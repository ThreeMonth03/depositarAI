"""What a night does with the data of the source before a candidate starts."""

import json
from unittest.mock import patch

from depositarai.catalog import metadata
from depositarai.catalog.build.policy import MAX_LINE_BYTES
from depositarai.operations import refresh_policy
from depositarai.operations.catalog import build_index
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.metadata_sync import (
    sync,
    visibility,
)

from .stand_in_site import RefreshFixture


class PrepareTests(RefreshFixture):
    def test_unreadable_records_are_left_out_and_named(self):
        self.rows[0]["notes"] = "x" * MAX_LINE_BYTES
        self.make_unreadable(self.rows[1:2])
        lookup = self.use_patch(visibility, "dataset_state")
        self.set_window()
        _, result = self.run_cli()
        self.assertEqual("refreshed", result["status"])
        lookup.assert_not_called()
        self.assertEqual([self.rows[0]["id"]], result["oversized_record_ids"])
        self.assertEqual([self.rows[1]["id"]], result["refused_record_ids"])
        self.assertEqual(
            len(self.rows) - 2, self.state()["active"]["documents"]
        )

    def test_a_refused_record_that_the_report_does_not_name(self):
        self.make_unreadable(self.rows[:1])
        lookup = self.use_patch(visibility, "dataset_state")

        def short_report(*args, **kwargs):
            report = self.sync_bundle(*args, **kwargs)
            for check in report["source_count_checks"]:
                del check["refused_record_ids"]
            return report

        with patch.object(sync, "sync", side_effect=short_report):
            result = self.run_window()
        self.assertEqual("refreshed", result["status"])
        lookup.assert_not_called()

    def make_unreadable(self, rows):
        limit = metadata.ARRAY_LIMITS["tags"]
        for row in rows:
            row["tags"] = [{"name": str(n)} for n in range(limit + 1)]

    @patch.object(refresh_policy, "DEFAULT_MAX_MISSING", 2)
    def test_many_unreadable_records_count_as_missing(self):
        self.make_unreadable(self.rows[:3])
        result = self.run_window()
        self.assertEqual(
            ("paused", "refresh_missing_limit"),
            (result["status"], result["reason"]),
        )
        self.assertEqual("seed", self.routed)

    def test_a_source_that_breaks_most_records_stops_the_download(self):
        self.make_unreadable(self.rows[:6])
        self.set_window()
        _, result = self.run_cli()
        self.assertEqual(
            ("failed", "source_record_invalid"),
            (result["status"], result["error_code"]),
        )
        self.assertEqual("seed", self.routed)

    def test_slow_sync_defers_without_a_candidate(self):
        def slow_sync(*args, **kwargs):
            report = self.sync_bundle(*args, **kwargs)
            self.advance(65 * 60)
            return report

        with patch.object(sync, "sync", side_effect=slow_sync):
            report = self.run_window()
        self.assertEqual("deferred", report["status"])
        self.assertEqual("prepare_deadline", report["reason"])
        self.assertEqual([], self.patches)
        self.assertEqual({"seed"}, self.manifests.keys())
        self.assertNotIn("pending", self.state())

    def test_vector_checkpoint_defers_with_the_candidate_retained(self):
        with patch.object(
            build_index, "build", return_value={"status": "checkpoint"}
        ):
            report = self.run_window()
        self.assertEqual("deferred", report["status"])
        self.assertEqual("prepare_deadline", report["reason"])
        self.assertEqual("stage_candidate", report["stage"])
        self.assertEqual([], self.patches)
        self.assert_rolled_back()
        self.assertNotEqual("seed", self.state()["previous"]["slot"])


class FieldLossTests(RefreshFixture):
    document_count = 12

    def prepare_rows(self):
        super().prepare_rows()
        for row in self.rows:
            row.update(
                start_time="2024-01-01",
                license_id="cc-by",
                license_title="CC-BY 4.0",
                tags=[{"name": "rain"}],
                organization={"title": "雨量站 Rain Lab"},
                process_step="Read twice",
            )

    def test_losses_warn_but_the_catalog_goes_live(self):
        for row in self.rows[:10]:
            row.update(
                start_time="2024/01/01",
                notes="",
                subjects=row.pop("tags"),
                organization={"title": "Rain Lab"},
                process_step="",
            )
        self.set_window()
        result = self.run_scheduled(0, "refreshed")
        self.assertEqual(
            result["bundle_id"], self.state()["active"]["bundle_id"]
        )
        examples = [row["id"] for row in self.rows[:3]]
        expected = {
            name: {"count": 10, "shared": 12, "examples": examples}
            for name in ("time", "notes", "tags", "process")
        }
        saved = json.loads((self.root / "last-run.json").read_bytes())
        for outcome in (result, saved, refresh_status.last_refresh()):
            self.assertEqual(expected, outcome["lost_entries"])
        self.assertEqual(result["next_step"], saved["next_step"])
        self.assertIn("10/12", saved["next_step"])
        code, preflight = self.run_cli("--preflight")
        self.assertEqual(0, code)
        self.assertEqual(expected, preflight["last_refresh"]["lost_entries"])
        self.assertEqual("ok", refresh_status.check())

    def test_ordinary_night_has_no_warning(self):
        for row in self.rows:
            row.update(title="New title", license_title="CC-BY 3.0")
        self.set_window()
        result = self.run_scheduled(0, "refreshed")
        self.assertNotIn("lost_entries", result)
        self.assertNotIn("next_step", result)
