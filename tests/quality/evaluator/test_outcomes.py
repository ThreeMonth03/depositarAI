"""Check the reasons and evidence of search and non-search outcomes."""

import unittest
from typing import get_args

from depositarai.api.conversation.wire.turn_replies import Reason
from depositarai.quality import contract, evaluator
from tests.quality.fixtures import (
    CSV_ONLY,
    SearchFixture,
    capture,
    non_search,
    plan_for,
    turn,
)
from tests.support.dataset_fixtures import (
    formats,
)


class SearchQualityTests(SearchFixture):
    def test_count_pages_and_text_counts_keep_their_reason(self):
        value = turn(None)
        value["expected"]["reason"] = "catalog_count"
        result = value["response"]["result"]
        result["reason"] = "catalog_count"
        self.assertIn("count_ranking_invalid", self.check(value)["issues"])
        result["search"].update(
            ranking="catalog-selection", rerank_status="not_run"
        )
        for notices in ([], ["Missing PDF"], ["2020", "5 datasets match."]):
            result["notices"] = notices
            self.assertIn("count_answer_missing", self.check(value)["issues"])
        result["notices"] = ["1 dataset matches: title contains “rain”."]
        self.assertEqual([], self.check(value)["issues"])
        result["reason"] = "none"
        self.assertIn("reason_mismatch", self.check(value)["issues"])
        text = non_search("ok", "catalog_count")
        self.assertIn("count_answer_missing", self.check(text)["issues"])
        text["response"]["result"]["message"] = "No dataset matches: rain."
        self.assertEqual([], self.check(text)["issues"])
        self.assertEqual("catalog_count", self.check(text)["reason"])


class QualityPlanTests(unittest.TestCase):
    def test_one_clarification_cannot_replace_another(self):
        for expected, actual in (
            ("missing_topic", "catalog_reference"),
            ("catalog_reference", "missing_topic"),
        ):
            with self.subTest(expected=expected, actual=actual):
                value = non_search("clarification_required", expected)
                value["response"]["result"]["reason"] = actual
                result = evaluator.evaluate(capture(value))
                self.assertEqual("failed", result["status"])
                self.assertIn(
                    "reason_mismatch", result["cases"][0]["turns"][0]["issues"]
                )

    def test_the_plan_knows_every_reason_of_the_api(self):
        # Plain searches, questions about one dataset and answers of an agent
        # have no plan.
        others = {"plan_unavailable", "agent_answer"}
        others |= {"catalog_metadata", "earlier_search"}
        self.assertEqual(
            {*get_args(Reason)} - others,
            set().union(*contract.OUTCOMES.values()),
        )

    def test_success_with_unapplied_lunar_time_requires_an_explicit_oracle(
        self,
    ):
        for time in (None, {"start": "2024", "end": "2024"}):
            with self.subTest(civil_time=time):
                value = turn(time)
                value["response"]["result"]["state"]["unapplied_time"] = {
                    "calendar": "lunar",
                    "text": "農曆112年",
                }
                result = evaluator.evaluate(capture(value))
                self.assertEqual("failed", result["status"])
                issues = result["cases"][0]["turns"][0]["issues"]
                self.assertIn("unapplied_time_not_evaluated", issues)
                self.assertNotIn("state_conditions_mismatch", issues)

    def test_outer_ok_cannot_hide_nested_unavailable_search(self):
        value = turn(None)
        value["response"]["result"]["search"]["status"] = "unavailable"
        result = evaluator.evaluate(capture(value))
        self.assertEqual("failed", result["status"])
        self.assertIn(
            "search_not_ok", result["cases"][0]["turns"][0]["issues"]
        )

    def test_ok_default_reason_none_is_checked_without_explicit_expectation(
        self,
    ):
        value = turn(None)
        self.assertNotIn("reason", value["expected"])
        value["response"]["result"]["reason"] = "unsafe"
        result = evaluator.evaluate(capture(value))
        self.assertEqual("failed", result["status"])
        self.assertIn(
            "reason_mismatch", result["cases"][0]["turns"][0]["issues"]
        )

    def test_non_search_outcomes_advance_version_without_state_commit(
        self,
    ):
        first = turn({"start": "2020", "end": "2025"}, formats=CSV_ONLY)
        state = first["response"]["result"]["state"]
        value = capture(
            first,
            non_search(
                "clarification_required",
                "missing_topic",
                version=2,
                state=state,
                retain_topic=True,
            ),
            non_search(
                "rejected", "unsafe", version=3, state=state, retain_topic=True
            ),
            turn(
                {"start": "2024", "end": "2024"},
                version=4,
                formats=CSV_ONLY,
                retain_topic=True,
            ),
        )
        result = evaluator.evaluate(value, plan_for(value))
        self.assertEqual("passed", result["status"])
        self.assertEqual(
            ["ok", "clarification_required", "rejected", "ok"],
            [row["status"] for row in result["cases"][0]["turns"]],
        )

    def test_first_non_search_can_keep_empty_topic_before_first_success(self):
        for status, reason in (
            ("clarification_required", "missing_topic"),
            ("rejected", "off_topic"),
        ):
            with self.subTest(status=status):
                value = capture(
                    non_search(status, reason), turn(None, version=2)
                )
                result = evaluator.evaluate(value, plan_for(value))
                self.assertEqual("passed", result["status"])
                self.assertEqual([], result["cases"][0]["turns"][0]["cards"])
                self.assertNotIn(
                    "catalog_manifest_sha256", result["cases"][0]["turns"][0]
                )

    def test_non_search_pollution_does_not_poison_next_refinement(
        self,
    ):
        for status, reason in (
            ("clarification_required", "missing_topic"),
            ("rejected", "unsafe"),
        ):
            for field, wrong in (
                ("topic", "另一個主題"),
                ("time", {"start": "2022", "end": "2022"}),
                ("formats", formats(["PDF"])),
                ("unapplied_time", {"calendar": "lunar", "text": "農曆112年"}),
            ):
                with self.subTest(status=status, field=field):
                    first = turn(
                        {"start": "2020", "end": "2025"}, formats=CSV_ONLY
                    )
                    second = non_search(
                        status,
                        reason,
                        version=2,
                        state=first["response"]["result"]["state"],
                        retain_topic=True,
                    )
                    third = turn(
                        {"start": "2024", "end": "2024"},
                        version=3,
                        formats=CSV_ONLY,
                        retain_topic=True,
                    )
                    value = capture(first, second, third)
                    plan = plan_for(value)
                    second["response"]["result"]["state"][field] = wrong
                    result = evaluator.evaluate(value, plan)
                    reports = result["cases"][0]["turns"]
                    self.assertIn(
                        "non_search_state_changed", reports[1]["issues"]
                    )
                    self.assertEqual([], reports[2]["issues"])

    def test_non_search_cannot_smuggle_search_or_source_metadata(self):
        for field in ("search", "source_metadata"):
            with self.subTest(field=field):
                value = non_search("rejected", "unsafe")
                positive = turn(None)
                if field == "search":
                    value["response"]["result"]["search"] = positive[
                        "response"
                    ]["result"]["search"]
                else:
                    value[field] = positive[field]
                result = evaluator.evaluate(capture(value))
                self.assertIn(
                    "unexpected_" + field,
                    result["cases"][0]["turns"][0]["issues"],
                )

    def test_non_search_still_checks_reason_version_and_revision(self):
        mutations = (
            ("reason", "off_topic", "reason_mismatch"),
            ("revision", "z" * 40, "revision_invalid"),
            ("version", True, "session_version_mismatch"),
            ("version", 1.0, "session_version_mismatch"),
            ("version", 0, "session_version_mismatch"),
        )
        for field, wrong, issue in mutations:
            with self.subTest(field=field, wrong=wrong):
                value = non_search("rejected", "unsafe")
                target = (
                    value["response"]
                    if field == "version"
                    else value["response"]["result"]
                )
                target[field] = wrong
                result = evaluator.evaluate(capture(value))
                self.assertIn(issue, result["cases"][0]["turns"][0]["issues"])
