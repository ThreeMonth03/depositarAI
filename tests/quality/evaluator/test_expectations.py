"""Check which time and outcome expectations a plan can express."""

import unittest

from depositarai.quality import contract, evaluator
from tests.quality.fixtures import capture, plan_for, turn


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
