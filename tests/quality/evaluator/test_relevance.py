"""Check how the evaluator scores cards against a relevance review."""

import pytest

from depositarai.quality import evaluator
from depositarai.quality.relevance import shown_cards
from tests.quality.fixtures import ReviewFixture, capture, non_search, turn
from tests.support.dataset_fixtures import (
    IDS,
)

# A card is m (match) or u (unconfirmed), and a second letter names the copies
# of one dataset. The page shows each card itself, on another one, or not.
OPENED = (
    ("m", None, None, "0", True),
    ("m1 m", None, None, "0 1", True),
    ("m m m", 2, None, "0 1 -", True),
    ("m m m", 1, 3, "0 1 2", True),
    ("m m m", 2, 1, "0 1 -", True),
    ("u m m", None, None, "- 1 2", True),
    ("ma m ma", None, None, "0 1 0", True),
    ("ma m ma", 2, None, "0 1 0", True),
    ("ua ma", 2, None, "1 1", True),
    ("m ma ma", 1, None, "0 - -", True),
    ("m ma ma", 0, None, "0 1 1", False),
    ("u ua ma", 2, None, "0 1 1", False),
)


@pytest.mark.parametrize(
    ("cards", "relevant", "compared", "found_on", "strong"), OPENED
)
def test_the_report_opens_the_cards_that_the_page_opens(
    cards, relevant, compared, found_on, strong
):
    listed = [
        {
            "dataset_id": str(index),
            "condition_status": {"m": "match", "u": "unknown"}[card[0]],
            "presentation": {"duplicate_key": card[1:]} if card[1:] else None,
        }
        for index, card in enumerate(cards.split())
    ]
    search = {
        "cards": listed,
        "relevant_count": relevant,
        "rerank_status": "applied",
    }
    shown = shown_cards(
        {"search": search, "comparison_visible_count": compared}
    )
    assert [card or "-" for card in shown.found_on.values()] == (
        found_on.split()
    )
    assert shown.strong is strong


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

    def test_the_fifth_hit_counts_but_the_sixth_does_not(self):
        case = "forest-survey-pdf-top-five"
        for position, hits in ((4, 1), (5, 0)):
            verdicts = ["irrelevant"] * 6
            verdicts[position] = "relevant"
            value, _ = self.assessed_turn(case, verdicts, 5)
            _, row = self.evaluate_turn(value)
            self.assertEqual(
                hits, row["relevance"]["top5"]["relevant_hit_count"]
            )

    def test_an_unjudged_fifth_card_can_still_meet_the_minimum(self):
        verdicts = ["irrelevant"] * 4 + ["timeout"]
        value, _ = self.assessed_turn(
            "forest-survey-pdf-top-five", verdicts, 5
        )
        _, row = self.evaluate_turn(value)
        self.assertIn("relevance_top_five_not_measured", row["issues"])
        self.assertNotIn("relevance_top_five_below_minimum", row["issues"])

    def test_a_relevant_card_stands_for_its_relevant_copy(self):
        for verdict, missed in (("relevant", 0), ("irrelevant", 1)):
            value, search = self.assessed_turn(
                "land-use-shp-zoning", [verdict, "relevant"], 2
            )
            for card in search["cards"]:
                card["presentation"] = {"duplicate_key": "a" * 64}
            _, row = self.evaluate_turn(value)
            self.assertEqual(missed, row["relevance"]["false_negative_count"])

    def test_an_open_list_misses_nothing(self):
        # All cards are strong without a cutoff, and none is with 0.
        for count, wrong in ((None, 1), (0, 0)):
            value, _ = self.assessed_turn(
                "land-use-shp-zoning", ["irrelevant", "relevant"], count
            )
            _, row = self.evaluate_turn(value)
            self.assertEqual(wrong, row["relevance"]["false_positive_count"])
            self.assertEqual(0, row["relevance"]["false_negative_count"])

    def test_a_review_counts_without_a_relevance_case(self):
        value, _ = self.assessed_turn(
            "land-use-shp-zoning", ["irrelevant", "relevant"], 1
        )
        del value["expected"]["relevance_case"]
        report, row = self.evaluate_turn(value)
        self.assertEqual(["relevance_label_mismatch"], row["issues"])
        summary = report["relevance_summary"]
        self.assertEqual(2, summary["judged_count"])
        self.assertEqual(1, summary["false_positive_count"])
        self.assertEqual(1, summary["false_negative_count"])

    def test_a_review_of_no_cards_changes_nothing(self):
        refused = non_search("rejected", "off_topic")
        failed, empty = turn(None), turn(None)
        failed["response"].pop("result")
        search = empty["response"]["result"]["search"]
        search.update(cards=[], candidate_count=0)
        search["condition_counts"]["not_checked"] = 0
        empty["source_metadata"] = {}
        for value, status in (
            (refused, "passed"),
            (failed, "failed"),
            (empty, "passed"),
        ):
            before = evaluator.evaluate(capture(value))
            self.assertEqual(status, before["status"])
            value["relevance_review"] = {
                "catalog_manifest_sha256": "b" * 64,
                "judgments": {},
            }
            self.assertEqual(before, evaluator.evaluate(capture(value)))

    def test_a_bad_field_is_an_issue_of_its_turn(self):
        for owner, field, bad in (
            ("result", "comparison_visible_count", 0),
            ("search", "relevant_count", 3),
            ("card", "presentation", [3]),
            ("card", "condition_status", [3]),
        ):
            value, search = self.assessed_turn(
                "land-use-shp-zoning", ["relevant", "relevant"], 2
            )
            owners = {
                "result": value["response"]["result"],
                "search": search,
                "card": search["cards"][0],
            }
            owners[owner][field] = bad
            _, row = self.evaluate_turn(value)
            self.assertIn(
                "condition_label_mismatch"
                if field == "condition_status"
                else "shown_cards_invalid",
                row["issues"],
            )
            self.assertEqual(2, row["relevance"]["judged_count"])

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
