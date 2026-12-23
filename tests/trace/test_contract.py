"""Trace wire versions, committed state replay and exact ranking inputs."""

import copy
import unittest

from depositarai.api.shared.stage_contract import (
    LegacyOverviewCandidate,
    OverviewCandidate,
    OverviewStage,
)
from depositarai.api.shared.stages import legacy_safe_excerpt
from depositarai.trace.contract import TRACE_VERSION, validate_event
from tests.trace.fixtures import (
    event,
    event_v3,
    event_v4,
    event_v5,
    event_v6,
    event_v7,
    overview_update,
)


class OverviewProjectionTests(unittest.TestCase):
    def test_sensitive_spans_cannot_preserve_allowlisted_words(self):
        for private in (
            'password="CSV data"',
            r'password="fixture\" CSV"',
            "Authorization: Bearer data",
            "Cookie: session=dataset; format=PDF",
            "CSV@example.test",
            '"data CSV"@example.test',
            '"fixtures/data includes/CSV.json"',
            r"fixtures\data\JSON",
            "https://example.test/records?kind=(JSON)",
            '密碼："資料\n包含 CSV"',
        ):
            source = f"datasets and {private}\ncoverage"
            with self.subTest(private=private):
                excerpt = legacy_safe_excerpt(source)
                self.assertEqual("datasets and ……coverage", excerpt)
                candidate = {"sources": [1], "decision": "kept"}
                LegacyOverviewCandidate.model_validate(
                    {**candidate, "raw_text": excerpt}
                )
                with self.assertRaisesRegex(
                    ValueError, "unsafe overview excerpt"
                ):
                    LegacyOverviewCandidate.model_validate(
                        {**candidate, "raw_text": source}
                    )

    def test_sensitive_span_crossing_excerpt_limit_is_still_masked(self):
        source = " " * 194 + "資料" + "x" * 12 + "@example.test"
        self.assertEqual(" " * 194 + "…", legacy_safe_excerpt(source))

    def test_only_candidate_decisions_and_citation_positions_round_trip(self):
        raw = {"sources": [None, 1, None], "decision": "invalid_sources"}
        self.assertEqual(
            raw, OverviewCandidate.model_validate(raw).model_dump()
        )
        with self.assertRaisesRegex(ValueError, "valid citations"):
            OverviewCandidate.model_validate({**raw, "decision": "kept"})
        with self.assertRaisesRegex(ValueError, "raw_text"):
            OverviewCandidate.model_validate({**raw, "raw_text": "資料"})

    def test_citation_results_must_cover_every_input_dataset(self):
        stage = overview_update(event_v5())["overview_update"]
        with self.assertRaisesRegex(ValueError, "does not match inputs"):
            OverviewStage.model_validate({**stage, "dataset_cited": []})


class EventVersionTests(unittest.TestCase):
    def test_stage_trace_preserves_only_discarded_catalog_field_names(self):
        value = event_v7()
        stages = value["stages"]
        stages["discarded_catalog_fields"] = ["data_type", "language"]
        self.assertEqual(value, validate_event(copy.deepcopy(value)))
        stages["discarded_catalog_fields"] = ["raw catalog value"]
        with self.assertRaises(ValueError):
            validate_event(value)

    def test_current_and_legacy_events_are_readable(self):
        self.assertEqual(7, TRACE_VERSION)
        for value in (
            event(1),
            event(2),
            event_v3(1),
            event_v3(2, score=4.5),
            event_v4(),
            event_v5(),
            event_v6(),
            event_v7(),
        ):
            with self.subTest(version=value["trace_version"]):
                self.assertEqual(value, validate_event(copy.deepcopy(value)))

    def test_legacy_excerpt_remains_readable_only_under_legacy_version(self):
        value = event_v6()
        stage = value["overview"]
        stage.update(status="failed", reason="all_removed", input_count=1)
        stage["candidates"] = [
            {
                "raw_text": "…提供 CSV。",
                "decision": "unsupported_content",
                "sources": [1],
            }
        ]
        self.assertEqual(value, validate_event(value))
        with self.assertRaisesRegex(ValueError, "raw_text"):
            validate_event({**value, "trace_version": 7})

    def test_events_without_later_plan_fields_read_as_defaults(self):
        for value in (event(1), event_v3(2)):
            old = copy.deepcopy(value)
            for state in (
                old["state_before"],
                old["state_after"],
                old["output"]["state"],
            ):
                del state["extensions"]
            for conditions in (
                old["execution"]["parsed_conditions"],
                old["execution"]["applied_conditions"],
                old["output"]["search"]["parsed_conditions"],
                old["output"]["search"]["applied_conditions"],
            ):
                del conditions["extensions"]
            if "plan" in old["execution"]:
                del old["execution"]["plan"]["extensions"]
            for card in old["output"]["search"]["cards"]:
                del card["temporal_coverage"]["source"]
            with self.subTest(version=value["trace_version"]):
                self.assertEqual(value, validate_event(old))

    def test_a_plan_with_retired_fields_reads_as_its_edits(self):
        value = event_v3(1)
        old = copy.deepcopy(value)
        old["execution"]["plan"].update(
            topic_zh=None,
            relative_time=None,
            clarification=None,
            place_evidence=None,
            period_selection=None,
            time_clear_text=None,
            resource_target={"format": "CSV", "role": "filter"},
            mention_roles={"1": "period", "2": "format"},
            decisions={
                "time": {
                    "operation": "set",
                    "source": "turn",
                    "text": "2024 年",
                }
            },
        )
        self.assertEqual(value, validate_event(old))
        old["execution"]["plan"]["unknown"] = None
        with self.assertRaisesRegex(ValueError, "unknown"):
            validate_event(old)

    def test_an_older_refusal_or_question_reads_without_a_plan(self):
        for action, status, reason in (
            ("reject", "rejected", "off_topic"),
            ("clarify", "clarification_required", "missing_topic"),
        ):
            value = event_v3(2)
            value["output"].update(
                status=status,
                reason=reason,
                search=None,
                state=copy.deepcopy(value["state_before"]),
            )
            value["state_after"] = copy.deepcopy(value["state_before"])
            value["execution"]["plan"] = {
                "action": action,
                "topic": None,
                "topic_zh": None,
                "time_op": "keep",
                "time": None,
                "lunar_time": None,
                "relative_time": None,
                "formats": "keep",
                "extensions": "keep",
                "reason": reason,
                "clarification": {"options": ["河川", "海岸"]},
            }
            with self.subTest(action=action):
                event = validate_event(value)
                self.assertIsNone(event["execution"]["plan"])
                self.assertEqual(value["state_after"], event["state_after"])

    def test_unknown_or_mistyped_versions_are_rejected(self):
        for version in (None, True, 1, 5, "4", 4.0):
            value = event_v3()
            if version is None:
                value.pop("trace_version")
            else:
                value["trace_version"] = version
            with self.subTest(version=version):
                with self.assertRaisesRegex(ValueError, "trace_version"):
                    validate_event(value)

    def test_each_version_keeps_its_own_execution_record(self):
        old, new = event(1), event_v3(1)
        old["execution"], new["execution"] = new["execution"], old["execution"]
        for value in (old, new):
            with self.subTest(version=value["trace_version"]):
                with self.assertRaises(ValueError):
                    validate_event(value)


class ReplayTests(unittest.TestCase):
    def test_v4_rejects_inputs_for_a_different_card_or_failed_ranking(self):
        value = event_v4()
        search = value["output"]["search"]
        search["rerank_status"] = "fallback"
        with self.assertRaisesRegex(
            ValueError, "trace_replay_ranking_invalid"
        ):
            validate_event(value)
        search["rerank_status"] = "applied"
        search["rerank_replay"]["inputs"][0]["dataset_id"] = "different"
        with self.assertRaisesRegex(
            ValueError, "invalid reranker replay card"
        ):
            validate_event(value)

    def test_a_committed_turn_must_equal_its_plan_applied(self):
        changes = {
            "missing-plan": lambda v: v["execution"].update(plan=None),
            "other-year": lambda v: v["execution"]["plan"]["time"].update(
                start="2022-01-01", end="2022-12-31"
            ),
            "kept-topic-dropped": lambda v: v["state_after"].update(
                topic="other"
            ),
            "output-state": lambda v: v["output"]["state"].update(
                topic="other"
            ),
            "clarify-plan": lambda v: v["execution"].update(
                plan={
                    **v["execution"]["plan"],
                    "action": "clarify",
                    "topic": None,
                    "time_op": "keep",
                    "time": None,
                    "formats": "keep",
                    "reason": "missing_topic",
                }
            ),
        }
        for name, change in changes.items():
            value = event_v3(2)
            change(value)
            with (
                self.subTest(change=name),
                self.assertRaisesRegex(
                    ValueError, "trace_replay_mismatch|trace_plan_missing"
                ),
            ):
                validate_event(value)

    def test_an_uncommitted_turn_leaves_the_state_unchanged(self):
        value = event_v3(2)
        value["output"].update(
            status="clarification_required",
            reason="ambiguous_time",
            search=None,
            state=copy.deepcopy(value["state_before"]),
        )
        value["state_after"] = copy.deepcopy(value["state_before"])
        value["execution"]["plan"] = None
        validate_event(value)
        value["state_after"]["topic"] = "changed"
        with self.assertRaisesRegex(ValueError, "trace_replay_mismatch"):
            validate_event(value)

    def test_non_search_catalog_decision_has_no_translation_to_validate(self):
        value = event_v4(2)
        value["output"].update(
            status="clarification_required",
            reason="catalog_reference",
            search=None,
            state=copy.deepcopy(value["state_before"]),
        )
        value["state_after"] = copy.deepcopy(value["state_before"])
        value["execution"].update(
            plan={"action": "ask_about_identified_record", "record_rank": 1},
            parsed_conditions=None,
            applied_conditions=None,
        )
        event = validate_event(value)
        self.assertEqual(
            event["execution"]["plan"], value["execution"]["plan"]
        )
        self.assertEqual(event["state_after"], value["state_before"])


class ScoreTests(unittest.TestCase):
    def test_serialized_relevance_requires_a_separable_score_prefix(self):
        value = event_v3(1, score=4.0)
        search = value["output"]["search"]
        search["cards"].extend(
            (
                {**search["cards"][0], "rank": 2, "rerank_score": 0.0},
                {**search["cards"][0], "rank": 3, "rerank_score": -3.0},
            )
        )
        search["relevant_count"] = 2
        validate_event(value)
        search["cards"][2]["rerank_score"] = 0.0
        with self.assertRaisesRegex(ValueError, "trace_scores_invalid"):
            validate_event(value)

    def test_relevance_allows_a_single_leading_exception(self):
        value = event_v3(1, score=-18.0)
        search = value["output"]["search"]
        search["relevant_count"] = 1
        validate_event(value)
        search["cards"].append(
            {**search["cards"][0], "rank": 2, "rerank_score": -13.0}
        )
        search["relevant_count"] = 2
        with self.assertRaisesRegex(ValueError, "trace_scores_invalid"):
            validate_event(value)

    def test_scores_cover_every_card_and_match_relevance(self):
        validate_event(event_v3(1, score=-2.0))
        changes = {
            "count-disagrees": (
                lambda s: s.update(relevant_count=0),
                "trace_scores_invalid",
            ),
            "partial": (
                lambda s: s["cards"].append(
                    {**s["cards"][0], "rank": 2, "rerank_score": None}
                ),
                "trace_scores_invalid",
            ),
            "not-a-number": (
                lambda s: s["cards"][0].update(rerank_score=float("nan")),
                "finite",
            ),
            "infinite": (
                lambda s: s["cards"][0].update(rerank_score=float("inf")),
                "finite",
            ),
        }
        for name, (change, message) in changes.items():
            value = event_v3(1, score=4.0)
            change(value["output"]["search"])
            with (
                self.subTest(change=name),
                self.assertRaisesRegex(ValueError, message),
            ):
                validate_event(value)


if __name__ == "__main__":
    unittest.main()
