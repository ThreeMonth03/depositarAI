"""Check the guard at the committed-state boundary with synthetic operands."""

import unittest

from search.api.conversation import extract
from search.api.conversation.check import condition_guard
from search.api.conversation.commit import CommittedSearch
from search.api.conversation.contract import SearchState, TurnPlan, TurnRequest

YILAN = "county:" + "10002"
TAIPEI = "county:" + "63000"


class ConditionGuardTests(unittest.TestCase):
    def check(self, query, proposed, previous=None, prepared_calendar=None):
        before = SearchState(topic="Dune transects", **(previous or {}))
        state = SearchState(
            topic=before.topic, **{**(previous or {}), **proposed}
        )
        plan = TurnPlan(
            action="refine",
            topic=None,
            reason="none",
            time_op="set" if state.time else "keep",
            time=state.time,
            formats="keep",
        )
        request = TurnRequest(query=query, state=before)
        committed, omissions = condition_guard.check_committed(
            request, CommittedSearch(plan, state, []), prepared_calendar
        )
        return committed, condition_guard.guard_notice(query, omissions, ())

    def test_blocks_a_negated_range_applied_as_positive(self):
        for query, operation in (
            ("排除 2016 年 5 月至 2017 年 6 月", "排除涵蓋期間"),
            ("Exclude May 2016 through June 2017", "Exclude coverage"),
        ):
            with self.subTest(query=query):
                result, notice = self.check(
                    query,
                    {"time": {"start": "2016-05", "end": "2017-06"}},
                    {"time": {"start": "2016-01", "end": "2016-12"}},
                )
                self.assertEqual(result.state.time.start, "2016-01")
                self.assertEqual(result.state.time.end, "2016-12")
                self.assertEqual(result.plan.time_op, "keep")
                self.assertIn(operation, notice)
                self.assertIn("2016-05", notice)
                self.assertIn("2017-06", notice)

    def test_names_a_detected_format_absent_from_the_committed_state(self):
        for query, label, row in (
            ("只要 TSV 格式", "納入格式 TSV", "條件列"),
            ("Use TSV format only", "Include format TSV", "filter row"),
        ):
            with self.subTest(query=query):
                result, notice = self.check(query, {})
                self.assertIsNone(result.state.formats)
                self.assertIn(row, notice)
                self.assertEqual(
                    notice.items[0]["params"]["labels"],
                    [{"kind": "literal", "value": label}],
                )

    def test_correct_state_does_not_emit_a_guard_notice(self):
        for query, conditions in (
            (
                "只要 ODS 格式，排除 PNG",
                {"include": ["ODS"], "exclude": ["PNG"]},
            ),
            (
                "ODS files only, exclude PNG",
                {"include": ["ODS"], "exclude": ["PNG"]},
            ),
            ("格式限 ODS排除 PNG", {"include": ["ODS"], "exclude": ["PNG"]}),
        ):
            with self.subTest(query=query):
                _, notice = self.check(
                    query, {"formats": {"mode": "any", **conditions}}
                )
                self.assertIsNone(notice)

    def test_unmentioned_conditions_remain_as_committed(self):
        previous = {
            "time": {"start": "2032", "end": "2033"},
            "formats": {"mode": "any", "include": ["ODS"], "exclude": []},
            "place": YILAN,
        }
        for query in ("排除 ODS", "Exclude ODS"):
            with self.subTest(query=query):
                committed, notice = self.check(
                    query,
                    {
                        "formats": {
                            "mode": "any",
                            "include": ["ODS", "PNG"],
                            "exclude": [],
                        }
                    },
                    previous,
                )
                self.assertEqual(
                    committed.state,
                    SearchState(topic="Dune transects", **previous),
                )
                self.assertIn("ODS", notice)

    def test_does_not_silently_reverse_endpoints(self):
        for query in (
            "從 2017 年 6 月到 2016 年 5 月",
            "From June 2017 through May 2016",
        ):
            with self.subTest(query=query):
                changed = {"time": {"start": "2016-05", "end": "2017-06"}}
                result, notice = self.check(query, changed)
                self.assertIsNone(result.state.time)
                self.assertIn("2017-06–2016-05", notice)
                result, notice = self.check(
                    query,
                    changed,
                    prepared_calendar=extract.calendar_for_search(query),
                )
                self.assertIsNotNone(result.state.time)
                self.assertIsNone(notice)

    def test_place_exclusion_checks_the_supported_area(self):
        for query in ("排除宜蘭縣", "Exclude Yilan County"):
            with self.subTest(query=query):
                result, notice = self.check(
                    query,
                    {"place": YILAN},
                    {"place": TAIPEI},
                )
                self.assertEqual(result.state.place, TAIPEI)
                self.assertIsNone(notice)
