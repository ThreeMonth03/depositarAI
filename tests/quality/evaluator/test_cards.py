"""Check card labels and coverage against source evidence."""

import copy
import unittest
from unittest.mock import patch

from depositarai.quality import evaluator, turn_check
from tests.quality.fixtures import (
    CSV_ONLY,
    SearchFixture,
    capture,
    plan_for,
    turn,
)
from tests.support.dataset_fixtures import (
    IDS,
    condition_document,
    formats,
)


class SearchQualityTests(SearchFixture):
    def test_known_outside_cannot_be_hidden_behind_a_match_label(self):
        value = turn(
            {"start": "2024", "end": "2024"},
            source=condition_document("2020", "2020", formats=CSV_ONLY),
        )
        search = value["response"]["result"]["search"]
        search["cards"][0]["condition_status"] = "match"
        search["condition_counts"].update(outside=0, match=1)
        issues = self.check(value)["issues"]
        self.assertIn("known_outside_result", issues)
        self.assertIn("condition_label_mismatch", issues)

    def test_missing_partial_and_unreadable_dates_remain_visible_unknowns(
        self,
    ):
        for start, end in (
            (None, None),
            ("2020", None),
            ("invalid date", "2025"),
        ):
            with self.subTest(start=start, end=end):
                value = turn(
                    {"start": "2024", "end": "2024"},
                    source=condition_document(start, end, formats=CSV_ONLY),
                )
                result = self.check(value)
                self.assertEqual(result["issues"], [])
                self.assertEqual(
                    result["information_availability"][
                        "unknown_condition_fraction"
                    ],
                    1,
                )

    def test_condition_parts_must_match_source_labels(self):
        value = turn(
            {"start": "2020", "end": "2025"},
            formats=formats(["CSV"], exclude=["ZIP"]),
            source=condition_document("2020", "2025", formats=["CSV", ""]),
        )
        card = value["response"]["result"]["search"]["cards"][0]
        self.assertEqual(
            card["condition_parts"], {"time": "match", "formats": "unknown"}
        )
        self.assertEqual(
            evaluator.evaluate(capture(value), plan_for(capture(value)))[
                "status"
            ],
            "passed",
        )
        card["condition_parts"] = {"time": "unknown", "formats": "match"}
        result = evaluator.evaluate(capture(value), plan_for(capture(value)))
        issues = result["cases"][0]["turns"][0]["issues"]
        self.assertIn("condition_parts_mismatch", issues)

    def test_a_capture_without_file_evidence_keeps_its_labels(self):
        value = turn(None)
        value["source_metadata"][IDS[0]]["resource_evidence"] = None
        self.assertEqual([], self.check(value)["issues"])

    def test_a_confirmed_reading_is_the_expected_card_format(self):
        value = turn(None)
        source = value["source_metadata"][IDS[0]]
        source["resource_formats"] = ["XLSX"]
        source["resource_evidence"] = [
            {
                "declared": "CSV",
                "extensions": ["xlsx"],
                "content": "CSV",
                "link": None,
            }
        ]
        card = value["response"]["result"]["search"]["cards"][0]
        card["resource_formats"] = ["CSV"]
        self.assertEqual([], self.check(value)["issues"])
        card["resource_formats"] = ["XLSX"]
        self.assertIn("formats_source_mismatch", self.check(value)["issues"])

    def test_dates_and_formats_must_come_from_same_source_document(self):
        value = turn({"start": "2024", "end": "2024"})
        card = value["response"]["result"]["search"]["cards"][0]
        card["temporal_coverage"].update(start="2024", end="2024")
        card["resource_formats"] = ["ZIP"]
        issues = self.check(value)["issues"]
        self.assertIn("coverage_source_mismatch", issues)
        self.assertIn("formats_source_mismatch", issues)

    def test_title_periods_are_shown_as_the_title_s(self):
        source = condition_document(title=("2025-05", "2025-05"))
        value = turn({"start": "2025", "end": "2025"}, source=source)
        card = value["response"]["result"]["search"]["cards"][0]
        self.assertEqual(
            card["temporal_coverage"],
            {
                "start": "2025-05",
                "end": "2025-05",
                "status": "complete",
                "source": "title",
            },
        )
        self.assertEqual(card["condition_status"], "match")
        self.assertEqual(self.check(copy.deepcopy(value))["issues"], [])
        # Showing no coverage, or the title's period as metadata, misleads.
        for shown in (
            {"start": None, "end": None, "status": "absent"},
            {**card["temporal_coverage"], "source": "metadata"},
        ):
            card["temporal_coverage"] = shown
            with self.subTest(shown=shown):
                self.assertIn(
                    "coverage_source_mismatch", self.check(value)["issues"]
                )

    def test_older_captures_without_a_coverage_source_show_metadata(self):
        value = turn({"start": "2024", "end": "2024"})
        card = value["response"]["result"]["search"]["cards"][0]
        card["temporal_coverage"]["source"] = None
        self.assertIn("coverage_source_mismatch", self.check(value)["issues"])
        del card["temporal_coverage"]["source"]
        self.assertNotIn(
            "coverage_source_mismatch", self.check(value)["issues"]
        )

    def test_missing_fields_duplicate_ids_and_rank_errors_fail(self):
        value = turn({"start": "2024", "end": "2024"})
        search = value["response"]["result"]["search"]
        search.pop("parsed_conditions")
        search["cards"].append(copy.deepcopy(search["cards"][0]))
        search.update(
            candidate_count=2,
            condition_counts={
                "match": 2,
                "unknown": 0,
                "outside": 0,
                "not_checked": 0,
            },
        )
        issues = self.check(value)["issues"]
        for issue in (
            "parsed_conditions_invalid",
            "duplicate_dataset_id",
            "card_rank_invalid",
        ):
            self.assertIn(issue, issues)

    def test_a_rank_cannot_skip_a_position(self):
        value = turn(None)
        value["response"]["result"]["search"]["cards"][0]["rank"] = 2
        self.assertIn("card_rank_invalid", self.check(value)["issues"])

    def test_malformed_source_format_container_is_not_valid_metadata(self):
        value = turn({"start": "2024", "end": "2024"})
        for field, formats_ in (
            ("resource_formats", "CSV"),
            ("resource_formats", ["CSV"] * 257),
            ("resource_declared_formats", ["CSV"] * 257),
        ):
            with self.subTest(field=field):
                sample = copy.deepcopy(value)
                sample["source_metadata"][IDS[0]][field] = formats_
                self.assertIn(
                    "source_metadata_invalid", self.check(sample)["issues"]
                )


class QualityBoundaryTests(unittest.TestCase):
    def test_card_header_issues_precede_source_failure(self):
        value = turn(None)
        card = value["response"]["result"]["search"]["cards"][0]
        card.update(rank=True, title=None)
        original = copy.deepcopy(card)
        invalid = copy.deepcopy(value["source_metadata"])
        invalid[IDS[0]]["resource_formats"] = "CSV"
        for metadata, code in (
            ({}, "source_metadata_missing"),
            (invalid, "source_metadata_invalid"),
        ):
            with (
                self.subTest(code=code),
                patch.object(
                    turn_check, "condition_fields"
                ) as condition_fields,
            ):
                issues, row = turn_check.check_card(card, metadata, {}, 1)
            self.assertEqual(
                issues, ["card_rank_invalid", "card_title_invalid", code]
            )
            self.assertIsNone(row)
            condition_fields.assert_not_called()
            self.assertEqual(card, original)
