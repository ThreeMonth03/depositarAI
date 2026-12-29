"""Check subject changes and the concepts that identify a topic."""

import copy
import unittest

from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.quality import contract, evaluator
from depositarai.quality.topic import matches_concepts
from tests.quality.fixtures import (
    capture,
    non_search,
    plan_for,
    turn,
)


class QualityPlanTests(unittest.TestCase):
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
