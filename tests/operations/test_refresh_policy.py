"""Review and skip receipts shared by the catalog refresh entry points."""

import unittest

from depositarai.operations import refresh_policy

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
        changed = [
            {"dataset_id": key, "fields": ["title"]} for key in DATASET_IDS
        ]
        for diff, expected in (
            (self.diff(status="no_search_change"), ("unchanged", None)),
            (self.diff(added=[DATASET_IDS[0]]), ("changed", None)),
            (
                self.diff(status="initial_snapshot"),
                ("paused", "refresh_baseline_missing"),
            ),
            (
                self.diff(missing=DATASET_IDS, changed=changed),
                ("paused", "refresh_missing_limit"),
            ),
            (
                self.diff(changed=changed),
                ("paused", "refresh_changed_limit"),
            ),
            (
                self.diff(
                    missing=DATASET_IDS,
                    review_reasons=["dataset_count_more_than_doubled"],
                ),
                ("paused", "refresh_count_anomaly"),
            ),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(
                    expected, refresh_policy.review(diff, 2, 2)[:2]
                )

    def test_what_was_accepted_or_confirmed_does_not_count(self):
        changed = [{"dataset_id": "old", "fields": ["groups"]}]
        doubled = ["dataset_count_more_than_doubled"]
        for changes, waived, reason in (
            ({"missing": DATASET_IDS}, {"first"}, None),
            ({"missing": DATASET_IDS}, {"old"}, "refresh_missing_limit"),
            ({"changed": changed}, {"old"}, None),
            ({"changed": changed}, set(), "refresh_changed_limit"),
            # So many new datasets need a new index.
            (
                {"added": DATASET_IDS, "review_reasons": doubled},
                set(DATASET_IDS),
                "refresh_count_anomaly",
            ),
        ):
            with self.subTest(changes=changes, waived=waived):
                status = "paused" if reason else "changed"
                self.assertEqual(
                    (status, reason),
                    refresh_policy.review(
                        self.diff(**changes), 2, 0, waived=waived
                    )[:2],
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
