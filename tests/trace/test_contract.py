"""Trace wire versions, committed state replay and exact ranking inputs."""

import copy
import unittest

from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared import rerank_replay
from depositarai.api.shared.stage_contract import (
    OverviewCandidate,
    OverviewStage,
    PlanningTrace,
)
from depositarai.trace.contract import validate_event
from tests.trace.fixtures import event, overview_update


class OverviewProjectionTests(unittest.TestCase):
    def test_only_candidate_decisions_and_citation_positions_round_trip(self):
        raw = {"sources": [None, 1, None], "decision": "invalid_sources"}
        self.assertEqual(
            raw, OverviewCandidate.model_validate(raw).model_dump()
        )
        for sources in (raw["sources"], [], [1, 2, 3, 4]):
            with self.assertRaisesRegex(ValueError, "valid citations"):
                OverviewCandidate.model_validate(
                    {"sources": sources, "decision": "kept"}
                )
        with self.assertRaisesRegex(ValueError, "raw_text"):
            OverviewCandidate.model_validate({**raw, "raw_text": "資料"})

    def test_citation_results_must_cover_every_input_dataset(self):
        stage = overview_update(event())["overview_update"]
        with self.assertRaisesRegex(ValueError, "does not match inputs"):
            OverviewStage.model_validate({**stage, "dataset_cited": []})


class EventTests(unittest.TestCase):
    def test_a_step_that_never_ran_has_no_trace_field(self):
        trace = PlanningTrace.model_validate({"Read": ["text"]})
        self.assertEqual({"Read": ["text"]}, trace.model_dump())

    def test_private_fields_and_false_completeness_are_rejected(self):
        for change in (
            {"timestamp": "2026-11-12T00:00:00"},
            {"unavailable_trace": ["private error sentinel"]},
            {"capture": {"complete": True, "gaps": ["upstream_unavailable"]}},
            {"timing_ms": {"backend_total": 1.0}},
            {"timing_ms": {"bff_total": float("inf")}},
            {"authorization": "credential sentinel"},
        ):
            with (
                self.subTest(fields=list(change)),
                self.assertRaises(ValueError),
            ):
                validate_event(event() | change)

    def test_an_overview_cannot_cite_a_card_below_the_relevance_cut(self):
        value = event(1, score=4.0)
        search = value["output"]["search"]
        other = "00000000-0000-4000-8000-000000000002"
        search["rerank_replay"] = None
        search["cards"].append(
            {
                **search["cards"][0],
                "rank": 2,
                "dataset_id": other,
                "rerank_score": -3.0,
            }
        )
        value["overview"] = overview_update(value)["overview_update"]
        validate_event(value)
        value["overview"]["dataset_ids"] = [other]
        with self.assertRaisesRegex(ValueError, "overview_datasets_invalid"):
            validate_event(value)
        search["cards"][1]["rerank_score"] = 1.0
        search["relevant_count"] = 2
        selected = value["overview"]["dataset_ids"]
        selected.insert(0, search["cards"][0]["dataset_id"])
        value["overview"]["dataset_cited"].append(False)
        validate_event(value)
        selected.reverse()
        with self.assertRaisesRegex(ValueError, "overview_datasets_invalid"):
            validate_event(value)

    def test_stage_trace_preserves_only_discarded_catalog_field_names(self):
        value = event()
        stages = value["stages"]
        stages["discarded_catalog_fields"] = ["data_type", "language"]
        self.assertEqual(value, validate_event(copy.deepcopy(value)))
        stages["discarded_catalog_fields"] = ["raw catalog value"]
        with self.assertRaises(ValueError):
            validate_event(value)

    def test_a_missing_stage_cannot_mean_it_was_skipped(self):
        value = event()
        value["stages"]["status"].pop("rerank")
        with self.assertRaisesRegex(ValueError, "missing stage status"):
            validate_event(value)

    def test_only_a_browse_can_change_a_filter_without_a_topic(self):
        value = event(2, score=None)
        value["input"]["query"] = ""
        with self.assertRaisesRegex(ValueError, "trace_query_missing"):
            validate_event(value)
        before, after = value["state_before"], value["state_after"]
        for state in (before, after, value["output"]["state"]):
            state.update(topic="", browse=True)
        value["output"]["search"].update(
            ranking="catalog-selection", filter_scope="catalog_selection"
        )
        validate_event(value)

    def test_an_empty_message_restores_only_a_topicless_browse(self):
        value = event(1, score=None)
        value["input"]["query"] = ""
        plan = value["execution"]["plan"]
        value["execution"]["plan"] = None
        with self.assertRaisesRegex(ValueError, "trace_query_missing"):
            validate_event(value)
        value["execution"]["plan"] = plan
        search = value["output"]["search"]
        search.update(
            ranking="catalog-selection",
            rerank_status="not_run",
            filter_scope="catalog_selection",
        )
        with self.assertRaisesRegex(ValueError, "trace_query_missing"):
            validate_event(value)
        value["execution"]["plan"].update(topic=None, browse=True)
        for state in (value["state_after"], value["output"]["state"]):
            state.update(topic="", browse=True)
        validate_event(value)
        search.update(
            ranking="opensearch-haystack-rrf", rerank_status="disabled"
        )
        with self.assertRaisesRegex(ValueError, "trace_query_missing"):
            validate_event(value)
        value["output"]["search"] = None
        with self.assertRaisesRegex(ValueError, "trace_query_missing"):
            validate_event(value)

    def test_only_a_catalog_selection_can_be_a_count_page(self):
        value = event(1, score=None)
        output = value["output"]
        search = output["search"]
        for reason in ("catalog_count_page", "catalog_count"):
            with self.subTest(reason=reason):
                output.update(reason=reason, search=search, status="ok")
                search.update(
                    ranking="opensearch-haystack-rrf",
                    rerank_status="disabled",
                    filter_scope="index_prefilter",
                )
                with self.assertRaisesRegex(ValueError, "invalid_count_page"):
                    validate_event(value)
                search.update(
                    ranking="catalog-selection",
                    rerank_status="not_run",
                    filter_scope="catalog_selection",
                )
                validate_event(value)
                output["status"] = "unavailable"
                with self.assertRaisesRegex(ValueError, "invalid_count_page"):
                    validate_event(value)
        output.update(reason="catalog_count_page", status="ok", search=None)
        with self.assertRaisesRegex(ValueError, "invalid_count_page"):
            validate_event(value)

    def test_events_with_and_without_a_ranking_are_readable(self):
        rounded = event(2)
        rounded["timing_ms"]["backend_total"] = 0.0
        for value in (event(1), rounded, event(2, score=None)):
            self.assertEqual(value, validate_event(copy.deepcopy(value)))

    def test_unknown_or_mistyped_versions_are_rejected(self):
        for version in (None, True, 1, 6, 8, "7", 7.0):
            value = event()
            if version is None:
                value.pop("trace_version")
            else:
                value["trace_version"] = version
            with self.subTest(version=version):
                with self.assertRaisesRegex(ValueError, "trace_version"):
                    validate_event(value)


class ReplayTests(unittest.TestCase):
    def test_replay_must_bind_each_call_and_cache_hit_once(self):
        replay = event()["output"]["search"]["rerank_replay"]
        manifest = replay["catalog_manifest_sha256"]
        revision = replay["release_revision"]
        ids = [replay["inputs"][0]["dataset_id"]]
        second = {**replay["inputs"][0], "dataset_id": "another"}
        for changes, error in (
            ({"calls": [[0]], "cache_hits": [0]}, "batch inputs"),
            (
                {
                    "inputs": [*replay["inputs"], second],
                    "calls": [[1]],
                    "cache_hits": [0, 0],
                },
                "input indices",
            ),
            (
                {"queries": replay["queries"] * 2},
                "duplicate reranker replay queries",
            ),
            ({"release_revision": "c" * 40}, "version identity"),
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(ValueError, error),
            ):
                rerank_replay.validate_replay(
                    {**replay, **changes}, ids, revision, manifest
                )
        with self.assertRaisesRegex(
            ValueError, "invalid reranker replay query"
        ):
            rerank_replay.validate_replay(
                {**replay, "queries": [{"sha256": "bad"}]},
                ids,
                revision,
                manifest,
            )

    def test_a_different_card_or_failed_ranking_is_rejected(self):
        value = event()
        search = value["output"]["search"]
        search["rerank_status"] = "fallback"
        with self.assertRaisesRegex(
            ValueError, "trace_replay_ranking_invalid"
        ):
            validate_event(value)
        search["rerank_status"] = "applied"
        search["rerank_replay"]["inputs"][0]["dataset_id"] = "different"
        with self.assertRaisesRegex(
            ValueError, "invalid reranker replay coverage"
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
        }
        for name, change in changes.items():
            value = event(2)
            change(value)
            with (
                self.subTest(change=name),
                self.assertRaisesRegex(
                    ValueError, "trace_replay_mismatch|trace_plan_missing"
                ),
            ):
                validate_event(value)

    def test_an_uncommitted_turn_leaves_the_state_unchanged(self):
        value = event(2)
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

    def test_only_a_search_without_a_plan_may_take_the_question(self):
        def degraded():
            value = event(2)
            state = SearchState(topic=value["input"]["query"]).model_dump()
            value["execution"].update(plan=None, applied_conditions=None)
            value["output"].update(status="degraded", state=state)
            value["output"]["search"].update(applied_conditions=None)
            value["state_after"] = copy.deepcopy(state)
            return value

        validate_event(degraded())
        plan = event(2)["execution"]["plan"]
        for part, change in (
            ("output", {"search": None}),
            ("execution", {"plan": plan}),
            ("input", {"query": "other"}),
        ):
            value = degraded()
            value[part].update(change)
            with (
                self.subTest(part=part),
                self.assertRaisesRegex(ValueError, "trace_replay_mismatch"),
            ):
                validate_event(value)

    def test_non_search_catalog_decision_has_no_translation_to_validate(self):
        value = event(2)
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
        read = validate_event(value)
        self.assertEqual(read["execution"]["plan"], value["execution"]["plan"])
        self.assertEqual(read["state_after"], value["state_before"])
        for reason in ("agent_answer", "catalog_count"):
            with self.subTest(reason=reason):
                value["output"].update(reason=reason, status="ok")
                with self.assertRaisesRegex(
                    ValueError, "catalog_metadata_has_search"
                ):
                    validate_event(value)
                value["execution"]["plan"] = None
                validate_event(value)
                value["execution"]["plan"] = read["execution"]["plan"]


class ScoreTests(unittest.TestCase):
    def test_serialized_relevance_requires_a_separable_score_prefix(self):
        value = event(1, score=4.0)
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
        value = event(1, score=-18.0)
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
        validate_event(event(1, score=-2.0))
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
            value = event(1, score=4.0)
            change(value["output"]["search"])
            with (
                self.subTest(change=name),
                self.assertRaisesRegex(ValueError, message),
            ):
                validate_event(value)


if __name__ == "__main__":
    unittest.main()
