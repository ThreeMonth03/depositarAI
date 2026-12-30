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

    def test_profile_changes_count_toward_the_change_limit(self):
        diff = self.diff(
            changed=[
                {"dataset_id": DATASET_IDS[0], "fields": ["resource_context"]}
            ]
        )
        self.assertEqual(
            ("changed", None), refresh_policy.review(diff, 2, 2)[:2]
        )
        self.assertEqual(
            ("paused", "refresh_changed_limit"),
            refresh_policy.review(diff, 2, 0)[:2],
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
            refresh_policy.review(report, 0, 0),
        )

    def test_every_pause_has_a_next_step(self):
        for reason in refresh_policy.PAUSE_REASONS:
            with self.subTest(reason=reason):
                result = refresh_policy.next_step({"reason": reason})
                self.assertTrue(result.get("next_step"))
        result = refresh_policy.next_step(
            {"error_code": "k3s_refresh_start_invalid"}
        )
        self.assertIn("refresh.start", result["next_step"])

    def test_a_warning_requires_ten_losses_and_one_percent(self):
        for count, shared, warn in (
            (9, 9, False),
            (10, 10, True),
            (10, 1000, True),
            (10, 1001, False),
            (11, 10, False),
        ):
            self.assertEqual(warn, refresh_policy.warn_of_loss(count, shared))

    def test_file_advice_precedes_both_warnings_on_a_successful_night(self):
        loss = {"count": 11, "shared": 25, "examples": ["a", "b", "c"]}
        report = {
            "files": {"stopped_by": "reader_failed"},
            "lost_entries": {"notes": loss, "time": loss},
        }
        step = refresh_policy.next_step(report)["next_step"]
        self.assertLess(
            step.index("read the files"), step.index("notes 11/25")
        )
        self.assertLess(step.index("notes 11/25"), step.index("time 11/25"))

    def test_whoever_accepts_a_change_sees_the_lost_entries_first(self):
        loss = {"count": 10, "shared": 1000, "examples": ["a", "b", "c"]}
        result = {
            "status": "paused",
            "reason": "refresh_changed_limit",
            "lost_entries": {"time": loss},
        }
        step = refresh_policy.next_step(result)["next_step"]
        self.assertLess(
            step.index("time 10/1000 (a, b, c)"), step.index("k3s-difference")
        )
        # Another failure needs its own repair, not a look at the source.
        result = {**result, "status": "failed", "reason": "blocked"}
        self.assertNotIn("time", refresh_policy.next_step(result)["next_step"])

    def test_file_reasons_have_the_same_advice_in_both_forms(self):
        for reason in refresh_policy.FILE_REASONS:
            direct = refresh_policy.next_step({"reason": reason})
            nested = refresh_policy.next_step(
                {"files": {"stopped_by": reason.removeprefix("files_")}}
            )
            self.assertEqual(nested, {**direct, "reason": reason})
            self.assertTrue(direct["next_step"])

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
