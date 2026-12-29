"""Check topic retention, browse mode and conversation refinements."""

from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.quality import contract, evaluator
from tests.quality.fixtures import (
    CSV_ONLY,
    SearchFixture,
    capture,
    plan_for,
    turn,
)
from tests.support.dataset_fixtures import (
    condition_document,
)


class SearchQualityTests(SearchFixture):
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

    def test_unconditioned_search_and_equivalent_date_precision(self):
        self.assertEqual(self.check(turn(None))["issues"], [])
        value = turn({"start": "2024", "end": "2024"})
        value["response"]["result"]["state"]["time"] = {
            "start": "2024-01-01",
            "end": "2024-12-31",
        }
        self.assertEqual(self.check(value)["issues"], [])
