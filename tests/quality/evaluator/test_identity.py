"""Check revision and catalog identity across turns of a case."""

import unittest

from depositarai.quality import evaluator
from tests.quality.fixtures import SearchFixture, capture, non_search, turn


class SearchQualityTests(SearchFixture):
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


class QualityPlanTests(unittest.TestCase):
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
