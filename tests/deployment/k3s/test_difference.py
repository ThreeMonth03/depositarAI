"""A large change at the source needs one approval, and only for itself."""

import json
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from depositarai import private_io
from depositarai.operations import refresh_policy, withdrawals
from depositarai.operations.catalog import build_index
from depositarai.operations.cli import main as run_command
from depositarai.operations.deployment.refresh import difference
from depositarai.operations.metadata_sync import ckan, visibility
from tests.deployment.k3s.test_refresh import RefreshFixture

GONE = 25


class ShortScanTests(unittest.TestCase):
    def test_every_missing_dataset_needs_its_own_confirmation(self):
        with (
            patch.object(withdrawals, "MAX_CONFIRMATIONS", 2),
            patch.object(difference.transport, "Pace") as pace,
            patch.object(ckan, "SITE", SimpleNamespace(filter="parks")),
        ):
            fetch = pace.return_value.fetch
            fetch.side_effect = [visibility.PRIVATE, visibility.NOT_FOUND]
            self.assertTrue(difference._confirmed_missing({"a", "b"}, 1))
            self.assertFalse(difference._confirmed_missing({"a", "b", "c"}, 1))
            fetch.side_effect = [visibility.PUBLIC, True, visibility.UNKNOWN]
            self.assertFalse(difference._confirmed_missing({"a", "b"}, 1))
            fetch.side_effect = [visibility.PUBLIC, True]
            self.assertTrue(difference._confirmed_missing({"a"}, 1))
            fetch.side_effect = [visibility.UNKNOWN, True]
            self.assertFalse(difference._confirmed_missing({"a"}, 1))
            self.assertEqual(8, fetch.call_count)
            with patch.object(ckan, "SITE", SimpleNamespace(filter="")):
                fetch.side_effect = [visibility.PUBLIC]
                self.assertFalse(difference._confirmed_missing({"a"}, 1))

    def test_an_approval_cannot_confirm_an_absence(self):
        diff = {
            "status": "review_required",
            "added": [],
            "changed": [],
            "missing": ["a"],
            "review_reasons": [],
        }
        cluster = SimpleNamespace(deadline=1)
        with (
            patch.object(difference, "accepted", return_value={("a", None)}),
            patch.object(difference, "confirmed_gone", return_value=set()),
            patch.object(
                difference, "_confirmed_missing", return_value=False
            ) as confirm,
        ):
            for deltas, expected in (
                ([1, 1], "paused"),
                ([1, 0], "changed"),
                ([1], "changed"),
            ):
                result = difference.review(
                    cluster,
                    {"root": "fixture"},
                    {},
                    diff,
                    None,
                    [{"max_delta": n} for n in deltas],
                )
                self.assertEqual(expected, result["status"])
            confirm.assert_called_once_with({"a"}, 1)

    def test_only_unconfirmed_removals_need_another_source_request(self):
        diff = {
            "status": "review_required",
            "added": [],
            "changed": [],
            "missing": ["a"],
            "review_reasons": [],
        }
        scans = [{"max_delta": 1}] * 2
        with (
            patch.object(difference, "accepted", return_value=set()),
            patch.object(difference, "confirmed_gone", return_value={"a"}),
            patch.object(difference, "_confirmed_missing") as confirm,
        ):
            cluster = SimpleNamespace(deadline=1)
            result = difference.review(
                cluster, {"root": "fixture"}, {}, diff, None, scans
            )
            self.assertEqual("changed", result["status"])
            confirm.assert_not_called()
            diff["review_reasons"] = ["dataset_count_more_than_doubled"]
            diff["missing"] = ["b"]
            result = difference.review(
                cluster, {"root": "fixture"}, {}, diff, None, scans
            )
            self.assertEqual("refresh_count_anomaly", result["reason"])
            confirm.assert_not_called()


class NightlyDifferenceTests(RefreshFixture):
    document_count = 45

    def night(self, day):
        """Run the timer of one night, and return the last line of its log."""
        self.set_window(day)
        return self.run_cli("--record-scheduled-result")[1]

    def command(self, *args):
        output = StringIO()
        arguments = [str(self.root / "config.json"), *args]
        with (
            patch.object(sys, "argv", ["cli", "k3s-difference", *arguments]),
            redirect_stdout(output),
        ):
            code = run_command()
        return code, json.loads(output.getvalue())

    def accept(self, result):
        code, report = self.command("--accept", result["difference"])
        self.assertEqual((0, "accepted"), (code, report["status"]))

    def assert_paused(self, result, reason):
        self.assertEqual(
            ("paused", reason), (result["status"], result["reason"])
        )
        self.assertEqual("seed", self.routed)
        self.assertEqual([], self.patches)
        self.assertEqual({self.seed.index}, self.indexes.keys())

    def test_one_approval_lets_a_large_removal_through(self):
        removed = self.rows[:GONE]
        del self.rows[:GONE]
        paused = self.night(15)
        self.assert_paused(paused, "refresh_missing_limit")
        self.assertIn("k3s-difference", paused["next_step"])
        record = json.loads((self.root / "last-run.json").read_bytes())
        self.assertEqual(paused["reason"], record["reason"])
        self.assertEqual(paused["next_step"], record["next_step"])

        _, shown = self.command()
        [found] = shown["differences"]
        self.assertEqual(paused["difference"], found["difference"])
        self.assertEqual((GONE, 0), (found["missing"], found["changed"]))
        examples = {row["id"]: row["title"] for row in removed}
        self.assertEqual(5, len(found["examples"]))
        self.assertLessEqual(found["examples"].items(), examples.items())
        self.assertIsNone(found["accepted_until"])

        self.accept(paused)
        self.assertEqual("refreshed", self.night(16)["status"])
        self.assertEqual(
            self.document_count - GONE, self.state()["active"]["documents"]
        )

    def test_an_approval_covers_nothing_that_happens_later(self):
        del self.rows[:21]
        self.accept(self.night(15))
        del self.rows[:21]
        self.assert_paused(self.night(16), "refresh_missing_limit")

    def test_a_damaged_file_accepts_nothing_and_is_written_again(self):
        del self.rows[:GONE]
        self.accept(self.night(15))
        path = self.root / difference.FILE
        path.write_bytes(path.read_bytes()[:-9])
        paused = self.night(16)
        self.assert_paused(paused, "refresh_missing_limit")
        self.accept(paused)
        self.assertEqual("refreshed", self.night(17)["status"])

    def test_an_approval_ends_by_itself(self):
        del self.rows[:GONE]
        self.accept(self.night(15))
        self.assert_paused(self.night(17), "refresh_missing_limit")

    @patch.object(refresh_policy, "DEFAULT_MAX_CHANGED", 2)
    def test_changed_datasets_are_accepted_as_they_were_found(self):
        def change(name):
            for row in self.rows[:3]:
                row["groups"] = [{"name": name}]

        change("first")
        self.accept(self.night(15))
        change("second")
        paused = self.night(16)
        self.assert_paused(paused, "refresh_changed_limit")
        self.accept(paused)
        self.assertEqual("refreshed", self.night(17)["status"])

    @patch.object(refresh_policy, "DEFAULT_MAX_CHANGED", 2)
    def test_an_approval_covers_only_the_location_as_it_was_found(self):
        def move(*point):
            for row in self.rows[:3]:
                row["spatial"] = {"type": "Point", "coordinates": point}

        move(121.3, 24.57)
        self.accept(self.night(15))
        # The text stays the same, so the document does, too.
        move(121.4, 24.57)
        paused = self.night(16)
        self.assert_paused(paused, "refresh_changed_limit")
        self.accept(paused)
        self.assertEqual("refreshed", self.night(17)["status"])

    @patch.object(build_index, "ALWAYS_ALLOWED", 0)
    def test_too_many_new_texts_need_a_new_index(self):
        for row in self.rows[:3]:
            row["title"] += " (revised)"
        result = self.night(15)
        code = "catalog_datasets_to_embed_limit"
        self.assertEqual(
            ("failed", code), (result["status"], result["error_code"])
        )
        self.assertIn("build a new index", result["next_step"])
        record = json.loads((self.root / "last-run.json").read_bytes())
        self.assertEqual(
            (code, result["next_step"]),
            (record["reason"], record["next_step"]),
        )
        self.assertEqual("seed", self.routed)

    def test_datasets_that_the_hourly_check_confirmed_are_not_missing(self):
        removed = [row["id"] for row in self.rows[:GONE]]
        del self.rows[:GONE]
        self.withdrawn = {
            key: {"evidence": "manual", "observed_at": "2026-12-15T18:05:00Z"}
            for key in removed
        }
        self.assert_paused(self.night(15), "refresh_missing_limit")
        for entry in self.withdrawn.values():
            entry["evidence"] = visibility.PRIVATE
        self.assertEqual("refreshed", self.night(16)["status"])

    def test_an_empty_source_changes_nothing(self):
        self.rows.clear()
        result = self.night(15)
        self.assertEqual(
            ("failed", "source_incomplete"),
            (result["status"], result["error_code"]),
        )
        self.assertEqual("seed", self.routed)

    def test_without_approval_every_night_pauses(self):
        del self.rows[:GONE]
        first = self.night(15)
        code, report = self.command("--accept", "0" * 12)
        self.assertEqual((1, "unknown"), (code, report["status"]))
        with private_io.locked_directory(self.root):
            code, report = self.command()
        self.assertEqual((1, "refresh_lock_busy"), (code, report["reason"]))
        second = self.night(16)
        self.assert_paused(second, "refresh_missing_limit")
        self.assertEqual(first["difference"], second["difference"])
