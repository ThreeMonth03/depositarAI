"""Keep source uncertainty, conversation state and plan identity distinct."""

import copy
import json
import unittest
from types import SimpleNamespace
from typing import get_args
from unittest.mock import patch

from depositarai.api.conversation.wire.turn_replies import Reason
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.operations.shared.paths import repository_root
from depositarai.quality import contract, evaluator
from depositarai.quality.topic import matches_concepts
from depositarai.reranker.contract import (
    MODEL_ID,
    MODEL_REVISION,
    MODEL_SHA256,
    PASSAGE_VERSION,
    PROMPT_SHA256,
    passage,
    replay_release_id,
    text_sha256,
)
from tests.quality.fixtures import capture, non_search, plan_for, turn
from tests.support.dataset_fixtures import (
    IDS,
    condition_document,
    formats,
    result,
)

CSV_ONLY = formats(["CSV"])


class SearchQualityTests(unittest.TestCase):
    def check(self, value):
        return evaluator.evaluate(capture(value))["cases"][0]["turns"][0]

    def test_a_refinement_can_fill_the_topic_limit(self):
        for length in (257, MAX_QUERY_CHARS, MAX_QUERY_CHARS + 1):
            with self.subTest(length=length):
                value = turn(None)
                state = value["response"]["result"]["state"]
                state["topic"] = "雨" * length
                issues = self.check(value)["issues"]
                self.assertEqual(
                    length > MAX_QUERY_CHARS, "topic_missing" in issues
                )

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

    def test_a_search_needs_a_subject_or_an_explicit_browse_flag(self):
        for fields in ({"topic": None}, {"topic": ""}, {"browse": 1}):
            value = turn(None)
            value["response"]["result"]["state"].update(fields)
            self.assertIn("topic_missing", self.check(value)["issues"])

    def test_browse_can_keep_an_empty_topic_or_change_to_a_search(self):
        first, second, third = [
            turn(None, version=n, formats=CSV_ONLY) for n in (1, 2, 3)
        ]
        for value in (first, second):
            result = value["response"]["result"]
            result["state"].update(browse=True, topic="")
            result["search"].update(
                ranking="catalog-selection",
                rerank_status="not_run",
                filter_scope="catalog_selection",
            )
        second["expected"]["retain_topic"] = True
        third["expected"]["topic_changed"] = True
        report = evaluator.evaluate(capture(first, second, third))
        self.assertEqual(
            [[], [], []],
            [row["issues"] for row in report["cases"][0]["turns"]],
        )
        third["expected"].update(topic_changed=False, retain_topic=True)
        report = evaluator.evaluate(capture(first, second, third))
        self.assertIn(
            "topic_not_retained", report["cases"][0]["turns"][2]["issues"]
        )
        second["expected"].update(topic_changed=True, retain_topic=False)
        report = evaluator.evaluate(capture(first, second))
        self.assertIn(
            "topic_not_changed", report["cases"][0]["turns"][1]["issues"]
        )
        state = first["response"]["result"]["state"]
        state["browse"] = False
        self.assertIn("topic_missing", self.check(first)["issues"])
        state.update(browse=True, topic="雨")
        self.assertIn("topic_missing", self.check(first)["issues"])

    def test_followup_changes_year_without_rewriting_declared_coverage(self):
        source = condition_document("2020", "2025", formats=["CSV", "PDF"])
        source.update(metadata_created="2010", metadata_modified="2026")
        result = evaluator.evaluate(
            capture(
                turn({"start": "2020", "end": "2025"}, source=source),
                turn(
                    {"start": "2024", "end": "2024"},
                    version=2,
                    source=source,
                    retain_topic=True,
                ),
                turn(
                    {"start": "2024", "end": "2024"},
                    version=3,
                    source=source,
                    retain_topic=True,
                    formats=CSV_ONLY,
                ),
            )
        )
        self.assertEqual(result["status"], "passed")
        last = result["cases"][0]["turns"][-1]
        self.assertEqual(
            last["cards"][0]["temporal_coverage"]["start"], "2020"
        )
        self.assertEqual(last["revision"], "a" * 40)
        self.assertEqual(last["search_revision"], "a" * 40)
        self.assertEqual(last["catalog_manifest_sha256"], "b" * 64)
        self.assertEqual(result["topical_relevance"], "not_evaluated")
        self.assertIn(
            "rrf_candidate_order_and_scores", result["unavailable_trace"]
        )

    def test_broken_refinement_is_separate_from_correct_source_metadata(self):
        first = turn({"start": "2020", "end": "2025"})
        second = turn(
            {"start": "2024", "end": "2024"}, version=2, retain_topic=True
        )
        second["response"]["result"]["state"].update(
            topic="水質", time=first["expected"]["time"]
        )
        result = evaluator.evaluate(capture(first, second))
        issues = result["cases"][0]["turns"][1]["issues"]
        self.assertIn("topic_not_retained", issues)
        self.assertIn("state_conditions_mismatch", issues)
        self.assertNotIn("coverage_source_mismatch", issues)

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

    def test_legacy_format_arrays_are_refused_not_reread(self):
        value = turn({"start": "2020", "end": "2025"}, formats=CSV_ONLY)
        value["response"]["result"]["state"]["formats"] = ["CSV"]
        result = evaluator.evaluate(capture(value), plan_for(capture(value)))
        issues = result["cases"][0]["turns"][0]["issues"]
        self.assertIn("state_conditions_invalid", issues)

    def test_extension_groups_are_part_of_the_state_oracle(self):
        group = {"mode": "any", "include": ["abc123"], "exclude": []}
        value = turn({"start": "2020", "end": "2025"})
        value["response"]["result"]["state"]["extensions"] = group
        result = evaluator.evaluate(capture(value), plan_for(capture(value)))
        issues = result["cases"][0]["turns"][0]["issues"]
        self.assertIn("state_conditions_mismatch", issues)
        expected = {"time": None, "formats": None, "extensions": group}
        self.assertEqual(
            contract.normalized(expected),
            {"extensions": ("any", ("abc123",), ())},
        )
        for bad in (["abc123"], {**group, "include": ["ABC123"]}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    contract.normalized({**expected, "extensions": bad})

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
        del card["temporal_coverage"]["source"]
        self.assertNotIn(
            "coverage_source_mismatch", self.check(value)["issues"]
        )

    def test_candidate_counts_describe_pool_not_just_final_cards(self):
        value = turn({"start": "2024", "end": "2024"})
        search = value["response"]["result"]["search"]
        search["candidate_count"] = 20
        search["condition_counts"].update(match=18, unknown=2)
        search["warnings"] = ["unknown_condition_results_retained"]
        result = self.check(value)
        self.assertEqual(result["issues"], [])
        self.assertEqual(
            result["information_availability"]["returned_count"], 1
        )
        self.assertEqual(
            result["information_availability"]["unknown_condition_fraction"], 0
        )

    def test_candidate_counts_cover_verified_returned_statuses(
        self,
    ):
        for source, counts in (
            (
                condition_document(None, None, formats=CSV_ONLY),
                {"match": 20, "unknown": 0},
            ),
            (
                condition_document("2020", "2025", formats=CSV_ONLY),
                {"match": 0, "unknown": 20},
            ),
        ):
            with self.subTest(counts=counts):
                value = turn({"start": "2024", "end": "2024"}, source=source)
                search = value["response"]["result"]["search"]
                search["candidate_count"] = 20
                search["condition_counts"].update(counts)
                search["warnings"] = []
                result = self.check(value)
                self.assertIn(
                    "candidate_condition_counts_underreported",
                    result["issues"],
                )
                self.assertIn("unknown_warning_missing", result["issues"])

    def test_zero_candidates_can_be_empty_but_positive_candidates_cannot(self):
        value = turn({"start": "2024", "end": "2024"})
        search = value["response"]["result"]["search"]
        search.update(
            cards=[],
            candidate_count=0,
            rerank_status="not_run",
            ranking="opensearch-haystack-rrf",
        )
        search["condition_counts"]["match"] = 0
        self.assertEqual(self.check(value)["issues"], [])
        search["candidate_count"] = 1
        search["condition_counts"]["match"] = 1
        self.assertIn("candidate_count_invalid", self.check(value)["issues"])

    def test_reply_identity_fields_are_required_valid_and_consistent(self):
        for owner, field, replacement, issue in (
            ("result", "revision", None, "revision_invalid"),
            ("search", "revision", "z" * 40, "search_revision_invalid"),
            ("search", "revision", "c" * 40, "revision_mismatch"),
            (
                "search",
                "catalog_manifest_sha256",
                "b" * 63,
                "catalog_manifest_sha256_invalid",
            ),
        ):
            with self.subTest(field=field, replacement=replacement):
                value = turn({"start": "2024", "end": "2024"})
                result = value["response"]["result"]
                target = result if owner == "result" else result["search"]
                if replacement is None:
                    target.pop(field)
                else:
                    target[field] = replacement
                self.assertIn(issue, self.check(value)["issues"])

    def test_one_case_cannot_mix_api_revisions_or_catalog_manifests(self):
        for change in ("revision", "catalog_manifest_sha256"):
            with self.subTest(change=change):
                first = turn({"start": "2020", "end": "2025"})
                second = turn(
                    {"start": "2024", "end": "2024"},
                    version=2,
                    retain_topic=True,
                )
                result = second["response"]["result"]
                if change == "revision":
                    result["revision"] = result["search"]["revision"] = (
                        "c" * 40
                    )
                else:
                    result["search"]["catalog_manifest_sha256"] = "d" * 64
                report_value = evaluator.evaluate(capture(first, second))
                self.assertIn(
                    "case_identity_changed",
                    report_value["cases"][0]["turns"][1]["issues"],
                )
        independent = capture(turn(None))
        another = capture(turn(None))["cases"][0]
        another["id"] = "another-snapshot"
        another["turns"][0]["response"]["result"]["search"][
            "catalog_manifest_sha256"
        ] = "c" * 64
        independent["cases"].append(another)
        self.assertEqual(evaluator.evaluate(independent)["status"], "passed")

    def test_unconditioned_search_and_equivalent_date_precision(self):
        self.assertEqual(self.check(turn(None))["issues"], [])
        value = turn({"start": "2024", "end": "2024"})
        value["response"]["result"]["state"]["time"] = {
            "start": "2024-01-01",
            "end": "2024-12-31",
        }
        self.assertEqual(self.check(value)["issues"], [])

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

    def test_malformed_source_format_container_is_not_valid_metadata(self):
        value = turn({"start": "2024", "end": "2024"})
        value["source_metadata"][IDS[0]]["resource_formats"] = "CSV"
        self.assertIn("source_metadata_invalid", self.check(value)["issues"])

    def test_capture_bounds_and_first_turn_retention_are_not_silent_passes(
        self,
    ):
        for value in (
            {"schema_version": True, "cases": []},
            capture(turn(None, retain_topic=True)),
            {"schema_version": 1, "cases": []},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                evaluator.evaluate(value)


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
                    evaluator, "condition_fields"
                ) as condition_fields,
            ):
                issues, row = evaluator.check_card(card, metadata, {}, 1)
            self.assertEqual(
                issues, ["card_rank_invalid", "card_title_invalid", code]
            )
            self.assertIsNone(row)
            condition_fields.assert_not_called()
            self.assertEqual(card, original)

    def test_early_returns_preserve_exact_committed_state(self):
        previous = {"topic": "earlier", "time": None, "formats": None}
        missing = turn(None)
        missing["response"].pop("result")
        unavailable = turn(None)
        unavailable["response"]["result"]["search"]["status"] = "unavailable"
        invalid_cards = turn(None)
        invalid_cards["response"]["result"]["search"]["cards"] = {}
        for value, code, observed in (
            (missing, "response_fields_missing", False),
            (unavailable, "search_not_ok", False),
            (invalid_cards, "cards_invalid", True),
        ):
            with self.subTest(code=code):
                report, state = evaluator.check_turn(value, 1, previous)
                self.assertEqual(report["issues"], [code])
                expected = (
                    value["response"]["result"]["state"]
                    if observed
                    else previous
                )
                self.assertIs(state, expected)

    def test_state_issue_order_precedes_search_early_return(self):
        value = turn(None, version=2, retain_topic=True)
        value["response"]["version"] = 9
        result = value["response"]["result"]
        result.update(revision="invalid")
        result["state"].update(
            topic="",
            time={"start": "invalid", "end": None},
            unapplied_time={"text": "農曆正月"},
        )
        result["search"]["status"] = "unavailable"
        report, state = evaluator.check_turn(value, 2, None)
        self.assertEqual(
            report["issues"],
            [
                "topic_missing",
                "topic_not_retained",
                "session_version_mismatch",
                "state_conditions_invalid",
                "unapplied_time_not_evaluated",
                "revision_invalid",
                "search_not_ok",
            ],
        )
        self.assertIsNone(state)

    def test_missing_turns_are_incomplete_with_unknown_evidence(self):
        expected = {"start": "2024", "end": "2024"}
        source = condition_document(None, None, formats=["CSV", "PDF"])
        value = capture(
            *(
                turn(
                    expected,
                    version=version,
                    retain_topic=version > 1,
                    source=source,
                )
                for version in range(1, 5)
            )
        )
        plan = plan_for(value)
        del value["cases"][0]["turns"][2:]
        report = evaluator.evaluate(value, plan)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(
            report["summary"],
            {
                "case_count": 1,
                "turn_count": 4,
                "captured_turn_count": 2,
                "passed_turn_count": 2,
                "failed_turn_count": 0,
                "unmeasured_turn_count": 2,
            },
        )
        rows = report["cases"][0]["turns"]
        self.assertEqual(rows[0]["issues"], [])
        self.assertEqual(
            rows[0]["information_availability"]["unknown_condition_fraction"],
            1.0,
        )
        self.assertEqual(rows[2]["issues"], ["turn_not_captured"])
        self.assertEqual(rows[3]["issues"], ["turn_not_captured"])
        self.assertEqual(report["topical_relevance"], "not_evaluated")
        self.assertEqual(report["plan_sha256"], contract.plan_digest(plan))


class QualityPlanTests(unittest.TestCase):
    def test_unknown_time_fields_cannot_be_normalized_out_of_an_oracle(self):
        for field in ("calendar", "updated_since", "unexpected"):
            with self.subTest(field=field):
                value = capture(turn({"start": "2024", "end": "2024"}))
                expected = value["cases"][0]["turns"][0]["expected"]
                expected["time"] = expected["time"] | {field: "unsupported"}
                with self.assertRaises(ValueError):
                    contract.validate_cases(plan_for(value))
                with self.assertRaises(ValueError):
                    evaluator.evaluate(value)

    def test_unknown_actual_time_fields_fail_state_and_search_assertions(self):
        for field in ("state", "parsed_conditions", "applied_conditions"):
            with self.subTest(field=field):
                value = capture(turn({"start": "2024", "end": "2024"}))
                plan = plan_for(value)
                result = value["cases"][0]["turns"][0]["response"]["result"]
                target = (
                    result["state"]
                    if field == "state"
                    else result["search"][field]
                )
                target["time"] = target["time"] | {"calendar": "unsupported"}
                report = evaluator.evaluate(value, plan)
                self.assertEqual("failed", report["status"])
                self.assertIn(
                    "state_conditions_invalid"
                    if field == "state"
                    else field + "_invalid",
                    report["cases"][0]["turns"][0]["issues"],
                )

    def test_supported_time_semantics_and_outer_expectations_still_pass(self):
        value = capture(turn({"start": "2024", "end": "2024"}))
        row = value["cases"][0]["turns"][0]
        row["expected"].update(status="ok", reason="none", topic_changed=False)
        semantics = {
            "field": "data_coverage",
            "relation": "overlaps",
            "endpoints": "inclusive",
        }
        row["expected"]["time"] = row["expected"]["time"] | semantics
        result = row["response"]["result"]
        for target in (
            result["state"],
            result["search"]["parsed_conditions"],
            result["search"]["applied_conditions"],
        ):
            target["time"] = target["time"] | semantics
        self.assertEqual(
            "passed", evaluator.evaluate(value, plan_for(value))["status"]
        )

    def test_malformed_or_unsupported_temporal_semantics_remain_invalid(self):
        for interval in (
            True,
            [],
            "2024",
            {"start": "2024"},
            {"start": "2024", "end": "2024", "field": "metadata_modified"},
            {"start": "2024", "end": "2024", "relation": "contains"},
            {"start": "2024", "end": "2024", "endpoints": "exclusive"},
            {"start": "2024-02-30", "end": "2024-02-30"},
        ):
            with self.subTest(interval=interval):
                value = capture(turn({"start": "2024", "end": "2024"}))
                value["cases"][0]["turns"][0]["expected"]["time"] = interval
                with self.assertRaises(ValueError):
                    contract.validate_cases(plan_for(value))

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

    def test_revised_expectation_needs_a_new_plan_and_fresh_capture(self):
        old_capture = capture(
            non_search("clarification_required", "missing_topic")
        )
        old_plan = plan_for(old_capture)
        revised_plan = copy.deepcopy(old_plan)
        revised_plan["cases"][0]["turns"][0]["expected"]["reason"] = (
            "catalog_reference"
        )
        before = copy.deepcopy(old_capture)
        self.assertNotEqual(
            contract.plan_digest(old_plan), contract.plan_digest(revised_plan)
        )
        with self.assertRaisesRegex(
            ValueError, "query or expectation differs"
        ):
            evaluator.evaluate(old_capture, revised_plan)
        self.assertEqual(before, old_capture)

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

    def test_non_search_revision_change_is_detected_between_successful_turns(
        self,
    ):
        first = turn(None)
        second = non_search(
            "rejected",
            "unsafe",
            version=2,
            state=first["response"]["result"]["state"],
            retain_topic=True,
        )
        second["response"]["result"]["revision"] = "c" * 40
        third = turn(None, version=3, retain_topic=True)
        result = evaluator.evaluate(capture(first, second, third))
        self.assertIn(
            "case_identity_changed", result["cases"][0]["turns"][1]["issues"]
        )
        self.assertEqual([], result["cases"][0]["turns"][2]["issues"])

    def test_empty_capture_retains_every_planned_case_and_turn_in_denominator(
        self,
    ):
        planned = capture(turn(None), turn(None, version=2, retain_topic=True))
        another = capture(turn(None))["cases"][0]
        another["id"] = "separate-session"
        planned["cases"].append(another)
        plan = plan_for(planned)
        result = evaluator.evaluate({"schema_version": 1, "cases": []}, plan)
        self.assertEqual("incomplete", result["status"])
        self.assertEqual(
            ["climate", "separate-session"],
            [row["id"] for row in result["cases"]],
        )
        reports = [row for case in result["cases"] for row in case["turns"]]
        self.assertEqual(3, len(reports))
        self.assertTrue(
            all(row["issues"] == ["turn_not_captured"] for row in reports)
        )
        self.assertEqual(contract.plan_digest(plan), result["plan_sha256"])

    def test_missing_last_turn_keeps_the_plan_and_marks_it_incomplete(
        self,
    ):
        value = capture(turn(None), turn(None, version=2, retain_topic=True))
        plan = plan_for(value)
        value["cases"][0]["turns"].pop()
        result = evaluator.evaluate(value, plan)
        self.assertEqual("incomplete", result["status"])
        self.assertEqual([], result["cases"][0]["turns"][0]["issues"])
        self.assertEqual(
            ["turn_not_captured"], result["cases"][0]["turns"][1]["issues"]
        )

    def test_empty_captured_case_requires_a_plan_and_retains_its_turns(self):
        value = capture(turn(None))
        plan = plan_for(value)
        value["cases"][0]["turns"].clear()
        with self.assertRaises(ValueError):
            evaluator.evaluate(value)
        result = evaluator.evaluate(value, plan)
        self.assertEqual("incomplete", result["status"])
        self.assertEqual(
            ["turn_not_captured"], result["cases"][0]["turns"][0]["issues"]
        )

    def test_plan_rejects_changed_or_unplanned_queries_and_turns(
        self,
    ):
        baseline = capture(turn({"start": "2024", "end": "2024"}))
        plan = plan_for(baseline)
        for mutation in ("query", "expected", "case", "turn"):
            with self.subTest(mutation=mutation):
                value = copy.deepcopy(baseline)
                if mutation == "query":
                    value["cases"][0]["turns"][0]["query"] += "。"
                elif mutation == "expected":
                    value["cases"][0]["turns"][0]["expected"]["time"][
                        "start"
                    ] = "2024-01-01"
                elif mutation == "case":
                    case = copy.deepcopy(value["cases"][0])
                    case["id"] = "unplanned-session"
                    value["cases"].append(case)
                else:
                    value["cases"][0]["turns"].append(turn(None, version=2))
                with self.assertRaises(ValueError):
                    evaluator.evaluate(value, plan)

    def test_plan_digest_ignores_json_layout_but_binds_query_and_turn_order(
        self,
    ):
        plan = plan_for(capture(turn(None), turn(None, version=2)))
        before = copy.deepcopy(plan)
        reordered = json.loads(
            json.dumps(plan, ensure_ascii=False, sort_keys=True, indent=4)
        )
        self.assertEqual(
            contract.plan_digest(plan), contract.plan_digest(reordered)
        )
        changed = copy.deepcopy(plan)
        changed["cases"][0]["turns"][0]["query"] += "，研究用"
        self.assertNotEqual(
            contract.plan_digest(plan), contract.plan_digest(changed)
        )
        reordered["cases"][0]["turns"].reverse()
        self.assertNotEqual(
            contract.plan_digest(plan), contract.plan_digest(reordered)
        )
        self.assertEqual(before, plan)

    def test_concepts_require_the_whole_new_subject_in_either_order(self):
        first = turn(None)
        second = turn(None, version=2)
        second["query"] = "改找冬季水鳥"
        second["expected"].update(
            topic_changed=True,
            topic_concepts=[["水鳥", "water birds"], ["冬季", "winter"]],
        )
        value = capture(first, second)
        state = second["response"]["result"]["state"]
        for topic in ("水鳥冬季", "冬季 水鳥", "WINTER Water Birds"):
            state["topic"] = topic
            self.assertEqual("passed", evaluator.evaluate(value)["status"])
        # A shorter form may come first, and a gap joins no new word.
        self.assertTrue(
            matches_concepts(
                "降雨量 每日", [["日", "每日"], ["雨量", "降雨量"]]
            )
        )
        self.assertTrue(matches_concepts("AB A", [["a"], ["ab"]]))
        # "aba" occurs twice, but only its second occurrence leaves "ab".
        self.assertTrue(matches_concepts("ababa", [["aba"], ["ab"]]))
        self.assertTrue(matches_concepts("C++", [["C++"]]))
        self.assertFalse(matches_concepts("aab", [["a.b"]]))
        self.assertFalse(
            matches_concepts(
                "air traffic quality", [["traffic"], ["air quality"]]
            )
        )
        for topic in ("烤麵包機", "水鳥", "冬季水鳥青蛙", "水鳥冬季水鳥"):
            state["topic"] = topic
            report = evaluator.evaluate(value)
            self.assertIn(
                "topic_mismatch", report["cases"][0]["turns"][1]["issues"]
            )

    def test_invalid_topic_concepts_are_rejected(self):
        for concepts in (
            None,
            [],
            [[]],
            ["winter"],
            "winter",
            {"winter": ["snow"]},
            [[""]],
            [["  "]],
            [[1]],
            [["a", "A"]],
            [["a"], ["a"]],
            [["a\x00"]],
            [["a", []]],
            [["a" * (MAX_QUERY_CHARS + 1)]],
        ):
            with self.subTest(concepts=concepts):
                row = turn(None)
                row["expected"]["topic_concepts"] = concepts
                with self.assertRaises(ValueError):
                    contract.validate_cases(plan_for(capture(row)))
        row = non_search("rejected", "unsafe")
        row["expected"]["topic_concepts"] = [["氣候"]]
        with self.assertRaises(ValueError):
            contract.validate_cases(plan_for(capture(row)))

    def test_topic_change_needs_new_topic_and_consistent_expectations(
        self,
    ):
        first = turn(None)
        second = turn(None, version=2)
        second["query"] = "改找河川資料"
        second["expected"]["topic_changed"] = True
        value = capture(first, second)
        result = evaluator.evaluate(value, plan_for(value))
        self.assertIn(
            "topic_not_changed", result["cases"][0]["turns"][1]["issues"]
        )
        second["response"]["result"]["state"]["topic"] = "河川"
        self.assertEqual(
            "passed", evaluator.evaluate(value, plan_for(value))["status"]
        )
        for conflict in ("first_turn", "retain_topic", "non_search"):
            with self.subTest(conflict=conflict):
                if conflict == "first_turn":
                    invalid = plan_for(capture(turn(None)))
                    invalid["cases"][0]["turns"][0]["expected"][
                        "topic_changed"
                    ] = True
                else:
                    invalid = plan_for(copy.deepcopy(value))
                    expected = invalid["cases"][0]["turns"][1]["expected"]
                    if conflict == "retain_topic":
                        expected["retain_topic"] = True
                    else:
                        expected.update(status="rejected", reason="unsafe")
                with self.assertRaises(ValueError):
                    contract.validate_cases(invalid)

    def test_invalid_outcome_expectations_and_boolean_flags_are_rejected(self):
        for fields in (
            {"status": "unavailable"},
            {"relevance_case": {"category": "rain", "examples": []}},
            {"status": True},
            {"reason": "unsafe"},
            {"status": "clarification_required"},
            {"status": "clarification_required", "reason": "unsafe"},
            {"status": "clarification_required", "reason": "unknown_reason"},
            {"status": "ok", "reason": "missing_topic"},
            {"status": "rejected", "reason": "missing_topic"},
            {"status": "rejected", "reason": 1},
            {"retain_topic": 1},
            {"topic_changed": 0},
            {"unexpected": "field"},
        ):
            with self.subTest(fields=fields):
                plan = plan_for(capture(turn(None)))
                plan["cases"][0]["turns"][0]["expected"].update(fields)
                with self.assertRaises(ValueError):
                    contract.validate_cases(plan)

    def test_query_validation_preserves_punctuation_and_raw_binding(
        self,
    ):
        value = capture(turn(None))
        raw_query = "  找  氣候資料，  類型不限  "
        value["cases"][0]["turns"][0]["query"] = raw_query
        plan = plan_for(value)
        self.assertEqual(plan, contract.validate_cases(plan))
        self.assertEqual(raw_query, plan["cases"][0]["turns"][0]["query"])
        self.assertEqual("passed", evaluator.evaluate(value, plan)["status"])
        value["cases"][0]["turns"][0]["query"] = "找 氣候資料, 類型不限"
        with self.assertRaises(ValueError):
            evaluator.evaluate(value, plan)
        for invisible in ("\u200b", "\u202e", "\x00", "\ud800"):
            with self.subTest(invisible=repr(invisible)):
                invalid = copy.deepcopy(plan)
                invalid["cases"][0]["turns"][0]["query"] = (
                    "找" + invisible + "氣候資料"
                )
                with self.assertRaises(ValueError):
                    contract.validate_cases(invalid)

    def test_canonical_case_plan_validates_with_all_supported_outcomes(self):
        path = repository_root() / "tests/fixtures/search-quality.json"
        plan = json.loads(path.read_text())
        self.assertEqual(plan, contract.validate_cases(plan))
        outcomes = {
            row["expected"].get("status", "ok")
            for case in plan["cases"]
            for row in case["turns"]
        }
        self.assertEqual(
            {"ok", "clarification_required", "rejected"}, outcomes
        )
        legacy = copy.deepcopy(plan)
        for case in legacy["cases"]:
            for row in case["turns"]:
                row["expected"].pop("topic_concepts", None)
        self.assertEqual(
            "28a142b52b61288aeed454757a0df6490e92926cfba61f65e2dd15163cdec809",
            contract.plan_digest(legacy),
        )
        self.assertEqual(
            "cbbcce6fb371e0dc54e91054fc9e0153db2fd213a6f52346dcbec738e7f5bac5",
            contract.plan_digest(plan),
        )


class RelevanceQualityTests(unittest.TestCase):
    def setUp(self):
        path = repository_root() / "tests/fixtures/search-quality.json"
        self.cases = {
            case["id"]: case["turns"][0]
            for case in json.loads(path.read_text())["cases"]
            if len(case["turns"]) == 1
            and "relevance_case" in case["turns"][0]["expected"]
        }

        self.bundle = SimpleNamespace(
            bundle_id="1" * 64,
            manifest_sha256="b" * 64,
            documents=[dict(result(1, 1.0), dataset_id=key) for key in IDS],
        )

    def assessed_turn(
        self, case_id, verdicts, relevant_count, *, ids=None, candidates=None
    ):
        planned = self.cases[case_id]
        expected = planned["expected"]
        formats = expected["formats"]
        metadata = condition_document(
            "2020", "2025", formats=formats["include"] if formats else ["PDF"]
        )
        value = turn(expected["time"], formats=formats, source=metadata)
        value.update(copy.deepcopy(planned))
        topic = "".join(forms[0] for forms in expected["topic_concepts"])
        value["response"]["result"]["state"]["topic"] = topic
        search = value["response"]["result"]["search"]
        card = search["cards"][0]
        source = value["source_metadata"][card["dataset_id"]]
        ids = IDS[: len(verdicts)] if ids is None else ids
        candidates = ids if candidates is None else candidates
        value["response"]["stages"] = {
            "status": {"rerank": "executed"},
            "rerank": [{"dataset_id": key} for key in reversed(candidates)],
        }
        search.update(
            cards=[
                dict(card, dataset_id=key, rank=i)
                for i, key in enumerate(ids, 1)
            ],
            candidate_count=len(ids),
            relevant_count=relevant_count,
            rerank_replay={
                "bundle_id": self.bundle.bundle_id,
                "catalog_manifest_sha256": self.bundle.manifest_sha256,
                "model_id": MODEL_ID,
                "model_revision": MODEL_REVISION,
                "model_sha256": MODEL_SHA256,
                "prompt_sha256": PROMPT_SHA256,
                "release_id": replay_release_id(
                    self.bundle.bundle_id, search["revision"]
                ),
                "release_revision": search["revision"],
                "passage_version": PASSAGE_VERSION,
                "calls": [list(range(len(candidates)))],
                "cache_hits": [],
                "queries": [
                    {
                        "text": "fixture query",
                        "sha256": text_sha256("fixture query"),
                    }
                ],
                "inputs": [
                    {
                        "dataset_id": key,
                        "query_index": 0,
                        "passage_sha256": text_sha256(passage(result(1, 1.0))),
                    }
                    for key in candidates
                ],
            },
        )
        search["condition_counts"][card["condition_status"]] = len(ids)
        value["source_metadata"] = dict.fromkeys(ids, source)
        value["relevance_review"] = {
            "catalog_manifest_sha256": search["catalog_manifest_sha256"],
            "judgments": dict(zip(ids, verdicts, strict=True)),
        }
        return value, search

    def evaluate_turn(self, value):
        captured = capture(value)
        report = evaluator.evaluate(
            captured, plan_for(captured), bundle=self.bundle
        )
        return report, report["cases"][0]["turns"][0]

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

    def test_failed_calls_and_uncertainty_stay_separate_from_misses(self):
        for count in (0, 3):
            value, _ = self.assessed_turn(
                "water-quality-photo-evidence",
                ["invalid_reply", "timeout", "undetermined"],
                count,
            )
            report, row = self.evaluate_turn(value)
            self.assertEqual("incomplete", report["status"])
            scored = row["relevance"]
            self.assertEqual("incomplete", scored["review_status"])
            self.assertEqual("invalid_reply", scored["top5"]["first_verdict"])
            self.assertEqual(0, scored["judged_count"])
            self.assertIsNone(scored["false_positive_count"])
            self.assertIsNone(scored["false_negative_count"])
            for name in ("invalid_reply", "timeout", "undetermined"):
                key = name + "_count"
                self.assertEqual(1, scored[key])
                self.assertEqual(1, report["relevance_summary"][key])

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

    def test_missing_or_mismatched_replay_cannot_pass(self):
        for field in (
            "model_id",
            "model_revision",
            "model_sha256",
            "prompt_sha256",
            "release_id",
            "release_revision",
            "catalog_manifest_sha256",
            "bundle_id",
            "calls",
            "cache_hits",
            "inputs",
            "query",
            "wrong_card",
        ):
            with self.subTest(field=field):
                value, search = self.assessed_turn(
                    "air-quality-english-pm25", ["relevant"], 1
                )
                replay = search["rerank_replay"]
                if field == "wrong_card":
                    replay["inputs"][0]["dataset_id"] = IDS[1]
                elif field == "query":
                    del replay["queries"][0]["text"]
                else:
                    del replay[field]
                report, row = self.evaluate_turn(value)
                self.assertEqual("incomplete", report["status"])
                self.assertEqual("incomplete", report["topical_relevance"])
                self.assertEqual(1, report["summary"]["unmeasured_turn_count"])
                self.assertEqual(
                    ["reranker_replay_not_measured"], row["issues"]
                )
                self.assertEqual(
                    "not_measured",
                    row["relevance"]["reranker_replay"]["status"],
                )
                self.assertEqual(
                    1, row["relevance"]["top5"]["relevant_hit_count"]
                )

    def test_wrong_replay_version_digests_and_batch_cannot_pass(self):
        for field, replacement in (
            ("model_sha256", "e" * 64),
            ("prompt_sha256", "e" * 64),
            ("release_revision", "e" * 40),
            ("calls", [[1]]),
        ):
            with self.subTest(field=field):
                value, search = self.assessed_turn(
                    "air-quality-english-pm25", ["relevant"], 1
                )
                search["rerank_replay"][field] = replacement
                report, row = self.evaluate_turn(value)
                self.assertEqual("incomplete", report["status"])
                self.assertEqual(
                    "not_measured",
                    row["relevance"]["reranker_replay"]["status"],
                )

    def test_incomplete_or_duplicate_input_coverage_cannot_pass(self):
        for calls, hits in (
            ([], []),
            ([[0]], []),
            ([[0, 0, 1]], []),
            ([[0, 1], [1]], []),
            ([[0, 1]], [1]),
            ([[0]], [1, 1]),
        ):
            with self.subTest(calls=calls, cache_hits=hits):
                value, search = self.assessed_turn(
                    "air-quality-english-pm25", ["relevant", "irrelevant"], 1
                )
                search["rerank_replay"].update(calls=calls, cache_hits=hits)
                report, row = self.evaluate_turn(value)
                self.assertEqual("incomplete", report["status"])
                self.assertEqual(
                    "not_measured",
                    row["relevance"]["reranker_replay"]["status"],
                )

    def test_replay_accepts_explicit_partial_and_full_cache_hits(self):
        for calls, hits in (([[0]], [1]), ([], [0, 1])):
            with self.subTest(calls=calls, cache_hits=hits):
                value, search = self.assessed_turn(
                    "air-quality-english-pm25", ["relevant", "irrelevant"], 1
                )
                search["rerank_replay"].update(calls=calls, cache_hits=hits)
                report, row = self.evaluate_turn(value)
                self.assertEqual("passed", report["status"])
                self.assertEqual(
                    "available", row["relevance"]["reranker_replay"]["status"]
                )

    def test_replay_reconciles_hidden_candidates_with_the_same_turn(self):
        value, search = self.assessed_turn(
            "air-quality-english-pm25", ["relevant"], 1, candidates=IDS[:3]
        )
        replay = search["rerank_replay"]
        replay["calls"] = [[0], [1, 2]]
        report, row = self.evaluate_turn(value)
        self.assertEqual("passed", report["status"])
        self.assertEqual(
            "available", row["relevance"]["reranker_replay"]["status"]
        )

        inputs = [
            *replay["inputs"],
            {**replay["inputs"][0], "dataset_id": IDS[3]},
        ]
        for case, indices, calls, missing in (
            ("whole batch omitted", (0,), [[0]], "rerank_candidate_coverage"),
            (
                "one candidate omitted",
                (0, 1),
                [[0], [1]],
                "rerank_candidate_coverage",
            ),
            (
                "extra candidate",
                (0, 1, 2, 3),
                [[0], [1, 2, 3]],
                "rerank_candidate_coverage",
            ),
            (
                "candidate replaced at the same count",
                (0, 1, 3),
                [[0], [1, 2]],
                "rerank_candidate_coverage",
            ),
            (
                "no complete list",
                (0, 1, 2),
                [[0], [1, 2]],
                "rerank_candidates",
            ),
        ):
            with self.subTest(case=case):
                broken = copy.deepcopy(value)
                reply = broken["response"]
                reply["result"]["search"]["rerank_replay"].update(
                    inputs=[inputs[index] for index in indices], calls=calls
                )
                if case == "no complete list":
                    del reply["stages"]["rerank"]
                report, row = self.evaluate_turn(broken)
                self.assertEqual("incomplete", report["status"])
                self.assertEqual(
                    {"status": "not_measured", "missing": [missing]},
                    row["relevance"]["reranker_replay"],
                )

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


if __name__ == "__main__":
    unittest.main()
