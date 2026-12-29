"""Check how the evaluator scores cards against a relevance review."""

from tests.quality.fixtures import ReviewFixture
from tests.support.dataset_fixtures import (
    IDS,
)


class RelevanceQualityTests(ReviewFixture):
    def test_a_plausible_card_cannot_hide_a_wrong_subject(self):
        row, _ = self.assessed_turn(
            "river-quality-csv-confirmed", ["relevant"], 1
        )
        row["response"]["result"]["state"]["topic"] = "烤麵包機"
        report, result = self.evaluate_turn(row)
        self.assertEqual("failed", report["status"])
        self.assertEqual(["topic_mismatch"], result["issues"])

    def test_plan_covers_the_six_research_scenarios(self):
        self.assertEqual(
            set(self.cases),
            {
                "air-quality-english-pm25",
                "water-quality-photo-evidence",
                "tainan-historical-map-coverage",
                "land-use-shp-zoning",
                "river-quality-csv-confirmed",
                "forest-survey-pdf-top-five",
            },
        )

    def test_river_label_errors_even_when_both_cards_match_conditions(self):
        value, _ = self.assessed_turn(
            "river-quality-csv-confirmed", ["irrelevant", "relevant"], 1
        )
        report, row = self.evaluate_turn(value)
        scored = row["relevance"]
        self.assertEqual("failed", report["status"])
        self.assertEqual(["relevance_label_mismatch"], row["issues"])
        self.assertEqual(
            (1, 1),
            (scored["false_negative_count"], scored["false_positive_count"]),
        )
        self.assertEqual(2, scored["condition_counts"]["match"])
        self.assertEqual(1, scored["top5"]["relevant_hit_count"])

    def test_tainan_and_two_location_cards_get_credit_before_the_cutoff(self):
        value, _ = self.assessed_turn(
            "tainan-historical-map-coverage",
            [
                "relevant",
                "irrelevant",
                "relevant",
                "irrelevant",
                "irrelevant",
                "relevant",
            ],
            3,
        )
        _, row = self.evaluate_turn(value)
        scored = row["relevance"]
        self.assertEqual(1, scored["false_positive_count"])
        self.assertEqual(1, scored["false_negative_count"])
        self.assertEqual(2, scored["top5"]["relevant_hit_count"])
        self.assertEqual(6, scored["condition_counts"]["not_checked"])

    def test_photo_with_insufficient_evidence_is_counted_separately(self):
        value, _ = self.assessed_turn(
            "water-quality-photo-evidence", ["relevant", "undetermined"], 2
        )
        report, row = self.evaluate_turn(value)
        self.assertEqual("passed", report["status"])
        scored = row["relevance"]
        self.assertEqual(0, scored["false_positive_count"])
        self.assertEqual(1, scored["undetermined_count"])
        self.assertEqual(1, scored["top5"]["judged_count"])

    def test_failed_call_keeps_a_partial_review_incomplete(self):
        value, _ = self.assessed_turn(
            "water-quality-photo-evidence", ["relevant", "timeout"], 2
        )
        report, row = self.evaluate_turn(value)
        self.assertEqual("incomplete", report["status"])
        self.assertIn("relevance_review_incomplete", row["issues"])
        self.assertEqual(1, row["relevance"]["judged_count"])
        self.assertEqual(0, row["relevance"]["false_positive_count"])

    def test_forest_first_card_and_top_five_regression_fails_acceptance(self):
        case = "forest-survey-pdf-top-five"
        judgments = dict(zip(IDS, ["relevant"] + ["irrelevant"] * 6))
        before, after = IDS[:6], IDS[1:7]
        value, _ = self.assessed_turn(case, [judgments[k] for k in before], 1)
        baseline, first = self.evaluate_turn(value)
        self.assertEqual("passed", baseline["status"])
        value, _ = self.assessed_turn(
            case, [judgments[k] for k in after], 0, ids=after
        )
        degraded, last = self.evaluate_turn(value)
        self.assertEqual(
            ("relevant", 1),
            (
                first["relevance"]["top5"]["first_verdict"],
                first["relevance"]["top5"]["relevant_hit_count"],
            ),
        )
        self.assertEqual(
            ("irrelevant", 0),
            (
                last["relevance"]["top5"]["first_verdict"],
                last["relevance"]["top5"]["relevant_hit_count"],
            ),
        )
        self.assertEqual("failed", degraded["status"])
        self.assertIn("relevance_first_card_mismatch", last["issues"])
        self.assertIn("relevance_top_five_below_minimum", last["issues"])

    def test_duplicate_cards_get_one_hit(self):
        value, _ = self.assessed_turn(
            "land-use-shp-zoning",
            ["relevant", "relevant"],
            2,
            ids=["reed", "reed"],
        )
        _, row = self.evaluate_turn(value)
        self.assertIn("duplicate_dataset_id", row["issues"])
        scored = row["relevance"]
        self.assertEqual(1, scored["judged_count"])
        self.assertEqual(1, scored["top5"]["relevant_hit_count"])

    def test_pooled_review_grades_the_returned_dataset(self):
        value, _ = self.assessed_turn(
            "land-use-shp-zoning", ["relevant"], 1, ids=["reed"]
        )
        value["relevance_review"]["judgments"]["moss"] = "relevant"
        _, row = self.evaluate_turn(value)
        self.assertEqual(1, row["relevance"]["judged_count"])
        self.assertEqual("complete", row["relevance"]["review_status"])

    def test_review_from_a_different_catalog_does_not_grade_the_cards(self):
        value, _ = self.assessed_turn("land-use-shp-zoning", ["relevant"], 1)
        value["relevance_review"]["catalog_manifest_sha256"] = "d" * 64
        report, row = self.evaluate_turn(value)
        self.assertEqual("incomplete", report["status"])
        self.assertIn("relevance_review_incomplete", row["issues"])
        self.assertEqual(1, row["relevance"]["unreviewed_count"])
        self.assertIsNone(row["relevance"]["false_positive_count"])
