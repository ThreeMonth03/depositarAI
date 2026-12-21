"""Review and skip receipts shared by the catalog refresh entry points."""

import unittest

import pytest

from search.operations import refresh_policy

pytestmark = pytest.mark.unit

DATASET_IDS = ["first", "second", "third"]


class ReviewTests(unittest.TestCase):
    def diff(self, **changes):
        return {
            "status": "review_required",
            "added": [],
            "missing": [],
            "changed": [],
            "review_reasons": [],
            **changes,
        }

    def test_review_pauses_for_each_reason_in_order(self):
        changed = {"dataset_id": DATASET_IDS[0], "fields": ["title"]}
        for diff, expected in (
            (self.diff(status="no_search_change"), ("unchanged", None)),
            (self.diff(added=[DATASET_IDS[0]]), ("changed", None)),
            (
                self.diff(status="initial_snapshot"),
                ("paused", "refresh_baseline_missing"),
            ),
            (
                self.diff(missing=DATASET_IDS, changed=[changed] * 3),
                ("paused", "refresh_missing_limit"),
            ),
            (
                self.diff(changed=[changed] * 3),
                ("paused", "refresh_changed_limit"),
            ),
            (
                self.diff(review_reasons=["dataset_count_more_than_doubled"]),
                ("paused", "refresh_count_anomaly"),
            ),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(
                    expected, refresh_policy.review(diff, 2, 2)[:2]
                )

    def test_explicit_profile_changes_still_require_review(self):
        diff = self.diff(
            changed=[
                {"dataset_id": DATASET_IDS[0], "fields": ["resource_context"]}
            ]
        )
        self.assertEqual(
            ("changed", None), refresh_policy.review(diff, 2, 2)[:2]
        )
        self.assertEqual(
            ("paused", "refresh_profiles_changed"),
            refresh_policy.review(diff, 2, 2, explicit_profiles=True)[:2],
        )

    def test_limits_are_bounded_integers(self):
        for value in (0, 20, refresh_policy.MAX_LIMIT):
            self.assertTrue(refresh_policy.valid_limit(value))
        for value in (-1, refresh_policy.MAX_LIMIT + 1, True, 1.0, "20"):
            self.assertFalse(refresh_policy.valid_limit(value))

    def test_counts_and_both_limits_include_the_exact_threshold(self):
        report = self.diff(
            added=["new"],
            missing=DATASET_IDS[:2],
            changed=[
                {"dataset_id": name, "fields": ["title"]}
                for name in DATASET_IDS[1:]
            ],
        )
        expected = {"added": 1, "missing": 2, "changed": 2}
        self.assertEqual(
            ("changed", None, expected), refresh_policy.review(report, 2, 2)
        )
        self.assertEqual(
            ("paused", "refresh_missing_limit", expected),
            refresh_policy.review(report, 1, 1),
        )
        self.assertEqual(
            ("paused", "refresh_changed_limit", expected),
            refresh_policy.review(report, 2, 1),
        )

    def test_no_search_change_precedes_review_thresholds(self):
        report = self.diff(
            status="no_search_change",
            missing=DATASET_IDS,
            review_reasons=["dataset_count_more_than_doubled"],
        )
        self.assertEqual(
            ("unchanged", None, {"added": 0, "missing": 3, "changed": 0}),
            refresh_policy.review(report, 0, 0, explicit_profiles=True),
        )

    def test_skip_receipt_is_fresh_and_has_a_fixed_reason(self):
        expected = {
            "schema_version": 1,
            "status": "skipped",
            "reason": "product_operation_busy",
        }
        report = refresh_policy.skipped()
        self.assertEqual(expected, report)
        report["status"] = "private"
        self.assertEqual(expected, refresh_policy.skipped())
