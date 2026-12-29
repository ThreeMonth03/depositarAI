"""Check that a follow-up question keeps what it does not change."""

import asyncio
from unittest.mock import patch

from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.facets import FacetLabels
from tests.support.conversation_http import CLOCK
from tests.support.dataset_fixtures import SHOWN_RECORDS, in_memory

from .fixtures import PlanningCase


class PlanningBoundaryTests(PlanningCase):
    @patch.object(FacetLabels, "supports_place", True)
    def test_a_correction_keeps_the_subject_and_format(self):
        for query in (
            "剛剛說錯了，是台北市2020年",
            "Sorry, Taipei 2020",
            "改成台北市2020年的，謝謝你",
            "narrow it down to Taipei in 2020",
        ):
            with self.subTest(query=query):
                plan = {
                    "kind": "refine",
                    "roles": {"1": "include", "2": "include"},
                }
                result = self.scripted_turn(query, plan, plan)
                state = result.state.model_dump()
                self.assertEqual("水鳥", state["topic"])
                self.assertEqual(["CSV"], state["formats"]["include"])
                self.assertEqual("2020", state["time"]["start"])
                self.assertTrue(state["place"].endswith(":63000"))

    def test_a_question_about_a_record_stays_a_question(self):
        plan = {
            "kind": "record_question",
            "roles": {"1": "include", "2": "include"},
        }
        first = {**plan, "kind": "refine"}
        result = self.scripted_turn("哪一筆有台北市2020年的資料", first, plan)
        self.assertIsNone(result.search)
        self.assertEqual("水鳥", result.state.model_dump()["topic"])
        self.assertEqual(
            ["CSV"], result.state.model_dump()["formats"]["include"]
        )
        self.assertEqual("ask_about_identified_record", result.plan.action)

    @patch.object(FacetLabels, "supports_place", True)
    def test_a_failed_reread_keeps_the_first_correction(self):
        plan = {"kind": "refine", "roles": {"1": "include", "2": "include"}}
        result = self.scripted_turn(
            "Sorry, Taipei 2020", plan, {"error": "planner_incomplete"}
        )
        self.assertEqual("水鳥", result.state.topic)
        self.assertEqual(["CSV"], result.state.formats.include)
        self.assertEqual("2020", result.state.time.start)

    def year_change(self, query, subject, topic=None, kind="refine"):
        self.backend.calls.clear()
        self.backend.plan = {
            "kind": kind,
            "topic": topic,
            "roles": {"1": "include"},
        }
        state = SearchState(
            topic=subject, time={"start": "2011", "end": "2011"}
        )
        request = TurnRequest(query=query, context=CLOCK, state=state)

        with (
            patch(SHOWN_RECORDS, return_value=[]),
            patch("asyncio.to_thread", in_memory),
        ):
            result = asyncio.run(self.engine.turn(request, "year"))
        self.assertEqual("ok", result.status)
        self.assertEqual("2012", result.state.time.start)
        self.assertEqual("2012", result.state.time.end)
        calls = self.backend.calls
        self.assertEqual(
            1, sum(op == "conversation_plan" for op, _, _ in calls)
        )
        (retrieval,) = (p for op, p, _ in calls if op == "retrieve")
        self.assertEqual(result.state.topic, retrieval["query"])
        return result

    def test_a_year_change_keeps_a_qualifier_the_planner_names(self):
        for query, subject, qualifier in (
            ("冬天的，2012 年", "水鳥", "冬天"),
            ("winter, 2012", "waterbirds", "winter"),
        ):
            with self.subTest(query=query):
                result = self.year_change(query, subject, qualifier)
                self.assertIn(qualifier, result.state.topic)
                self.assertEqual([], result.notices)

    def test_a_year_change_does_not_invent_a_dropped_condition(self):
        for query, subject in (
            ("sorry, 2012", "birds"),
            ("go back to 2012", "birds"),
            ("不好意思，是 2012 年", "水鳥"),
            ("bird 2012", "birds"),
        ):
            with self.subTest(query=query):
                result = self.year_change(query, subject)
                self.assertEqual(subject, result.state.topic)
                self.assertEqual([], result.notices)

    def test_a_year_change_without_lost_words_is_quiet(self):
        for query, subject, topic, kind in (
            ("Please change to 2012", "birds", None, "refine"),
            ("2012, thanks", "birds", None, "refine"),
            ("Thank you, 2012", "birds", None, "refine"),
            ("Waterbirds, 2012", "waterbirds", None, "refine"),
            ("2012 年，謝謝", "水鳥", None, "refine"),
            ("請問 2012 年呢", "水鳥", None, "refine"),
            ("2012 年的水鳥", "水鳥", None, "refine"),
            ("winter, 2012", "birds", "winter", "refine"),
            ("找蝴蝶，2012 年", "水鳥", "蝴蝶", "new_search"),
        ):
            with self.subTest(query=query):
                result = self.year_change(query, subject, topic, kind)
                self.assertEqual([], result.notices)
