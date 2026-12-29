"""Check how failed judgments and uncertainty affect the review."""

import pytest

from tests.quality.fixtures import ReviewFixture


class RelevanceQualityTests:
    # Keep the unittest class name while pytest supplies individual cases.
    __test__ = True

    @pytest.mark.parametrize("count", [0, 3], ids=["none", "all"])
    def test_failed_calls_and_uncertainty_stay_separate_from_misses(
        self, count
    ):
        review = ReviewFixture()
        review.setUp()
        value, _ = review.assessed_turn(
            "water-quality-photo-evidence",
            ["invalid_reply", "timeout", "undetermined"],
            count,
        )
        report, row = review.evaluate_turn(value)
        review.assertEqual("incomplete", report["status"])
        scored = row["relevance"]
        review.assertEqual("incomplete", scored["review_status"])
        review.assertEqual("invalid_reply", scored["top5"]["first_verdict"])
        review.assertEqual(0, scored["judged_count"])
        review.assertIsNone(scored["false_positive_count"])
        review.assertIsNone(scored["false_negative_count"])
        for name in ("invalid_reply", "timeout", "undetermined"):
            key = name + "_count"
            review.assertEqual(1, scored[key])
            review.assertEqual(1, report["relevance_summary"][key])
