"""Check the binding of a capture to a plan and its missing turns."""

import copy
import json
import unittest

from depositarai.operations.shared.paths import repository_root
from depositarai.quality import contract, evaluator
from tests.quality.fixtures import (
    SearchFixture,
    capture,
    non_search,
    plan_for,
    turn,
)
from tests.support.dataset_fixtures import (
    condition_document,
)


class SearchQualityTests(SearchFixture):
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
