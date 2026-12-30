"""Check which list and record a follow-up question refers to."""

import json
from unittest.mock import patch

from depositarai.api.conversation import planning
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.facets import FacetLabels
from tests.support.dataset_fixtures import IDS

from .fixtures import CENSUS, WATERBIRDS, PlannerHTTPCase

EVIDENCE = "depositarai.api.conversation.catalog_records.evidence"


class ConversationHTTPTests(PlannerHTTPCase):
    @patch.object(FacetLabels, "supports_place", True)
    def test_a_complete_request_after_an_unrelated_list_retrieves(self):
        result, _ = self.planned_turn(
            "2021年臺南的橋梁資料",
            {
                "kind": "record_question",
                "roles": {"1": "include", "2": "include"},
            },
            {
                "kind": "new_search",
                "topic": "橋梁",
                "roles": {"1": "include", "2": "include"},
            },
            shown=(CENSUS, "水鳥分布"),
            earlier_topics=["降雨"],
        )
        self.assertEqual("ok", result["status"])
        self.assertIn("橋梁", self.retrieved()["query"])
        self.assertEqual("new_search", result["plan"]["action"])
        changes = result["changes"]
        self.assertEqual("prefer:67000", changes["added"]["place"])
        self.assertEqual("2021", changes["added"]["time"]["start"])
        self.assertEqual(["CSV"], changes["removed"]["formats"]["include"])
        self.assertEqual("2011", changes["removed"]["time"]["start"])

    def test_a_question_can_mean_the_list_of_an_earlier_search(self):
        question = "What was the second bus dataset about?"
        asked = {"kind": "record_question", "record": 2}
        with patch(EVIDENCE) as evidence:
            result, messages = self.planned_turn(
                question,
                asked,
                {"words": "bus", "list": "bus"},
                shown=(CENSUS, "水鳥"),
                earlier_topics=["bus"],
            )
        evidence.assert_not_called()
        self.assertEqual(
            {"page": "水鳥", "before": ["bus"], "question": question},
            messages[1],
        )
        self.assertEqual("earlier_search", result["reason"])
        self.assertEqual([], result["notices"])
        self.assertIn("bus", result["message"])
        self.assertIsNone(result["search"])
        self.assertIsNone(result["plan"]["record_rank"])
        self.assertEqual(1, result["plan"]["earlier_search"])
        self.assertEqual(
            SearchState.model_validate(WATERBIRDS).model_dump(),
            result["state"],
        )

    def test_the_notice_names_the_earlier_search_that_is_meant(self):
        result, _ = self.planned_turn(
            "What was the second bus dataset about?",
            {"kind": "record_question", "record": 2},
            {"words": "bus", "list": "bus"},
            shown=(CENSUS, "水鳥"),
            earlier_topics=["otters", "bus"],
        )
        self.assertEqual(2, result["plan"]["earlier_search"])
        self.assertIn("“bus”", result["message"])

    def test_a_question_means_the_list_on_the_page_in_doubt(self):
        asked = {"kind": "record_question"}
        for given in (
            {"words": None, "list": "水鳥"},
            {"words": "first", "list": "tram", "outside_schema": True},
            # The question never says so.
            {"words": None, "list": "bus"},
            {"words": "the bus list", "list": "bus"},
            TimeoutError(),
        ):
            with self.subTest(given=given):
                result, _ = self.planned_turn(
                    "Who made the first one?",
                    asked,
                    given,
                    earlier_topics=["bus"],
                )
                self.assertEqual(1, result["plan"]["record_rank"])

    def test_only_a_question_about_a_dataset_asks_for_its_list(self):
        for plan, fields in (
            ({"kind": "new_search", "topic": "bus"}, {}),
            (
                {"kind": "record_question", "record": 1},
                {"record_question": "Who made it?"},
            ),
        ):
            with self.subTest(plan=plan):
                _, messages = self.planned_turn(
                    "the bus one", plan, earlier_topics=["bus"], **fields
                )
                self.assertNotIn("bus", json.dumps(messages[0]["search"]))
                self.assertEqual(1, len(messages))

    def test_the_answer_about_the_dataset_keeps_its_time(self):
        with patch.object(planning, "ANSWER_TIMEOUT_S", 120):
            result, messages = self.planned_turn(
                "Who made the first one?",
                {"kind": "record_question"},
                earlier_topics=["bus"],
            )
        self.assertEqual(1, len(messages))
        self.assertEqual(1, result["plan"]["record_rank"])

    def test_a_question_without_titles_can_still_choose_a_dataset(self):
        """The program has asked which dataset an earlier question means."""
        question = "有哪些檔案?"
        with patch(EVIDENCE, return_value=None):
            value, asked = self.planned_turn(
                "冬天那個",
                {"kind": "refine", "topic": CENSUS},
                {"kind": "record_question", "record": 1},
                record_question=question,
                previous_dataset_ids=[IDS[0]],
            )
        self.assertEqual({"1": ""}, asked[1]["shown"])
        self.assertEqual(question, asked[1]["open_question"])
        self.assertEqual(1, value["plan"]["record_rank"])
        self.assertTrue(value["plan"]["continue_record_question"])
