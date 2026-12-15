"""Exercise action and time checks with synthetic turns."""

import unittest

from search.api.conversation import extract
from search.api.conversation.check import ConditionOutcome, action, time
from search.api.conversation.contract import (
    Interval,
    PlanRequest,
    SearchState,
    TurnPlan,
    TurnRequest,
    TurnResponse,
)
from search.api.conversation.engine import ConditionLimits, PlanningInputs


def search_plan(**patch):
    return TurnPlan.model_validate(
        {
            "action": "new_search",
            "topic": "salt marsh surveys",
            "time_op": "keep",
            "time": None,
            "formats": "keep",
            "reason": "none",
            **patch,
        }
    )


class ActionCheckTests(unittest.TestCase):
    def test_topic_switch_corrects_a_legacy_refinement(self):
        for query in (
            "改找 salt marsh surveys",
            "改查鹽沼植被調查",
        ):
            with self.subTest(query=query):
                request = TurnRequest(
                    query=query, state=SearchState(topic="harbor tides")
                )
                evidence = extract.read(request)
                plan = search_plan(action="refine")
                checked = action.topic_switch_plan(
                    plan, request, evidence.text
                )
                self.assertEqual(checked.action, "new_search")

    def test_browse_followup_preserves_the_committed_browse(self):
        for query in ("Find dune transects", "請找沙丘樣線"):
            with self.subTest(query=query):
                request = TurnRequest(
                    query=query, state=SearchState(browse=True)
                )
                checked = action.browse_followup(
                    search_plan(topic=query),
                    request,
                    extract.read(request).text,
                )
                self.assertEqual("refine", checked.action)

    def test_search_first_respects_requests_to_choose(self):
        for query in (
            "Let me decide before you search for dune transects",
            "等我挑好再查沙丘樣線",
        ):
            with self.subTest(query=query):
                request = TurnRequest(query=query)
                reply = TurnResponse(
                    status="clarification_required",
                    message="Which survey?",
                    reason="missing_topic",
                    state=request.state,
                    revision="test",
                )
                text = extract.read(request).text
                self.assertFalse(
                    action.recover_condition_question(reply, request, text)
                )
                ordinary = TurnRequest(query="dune transects")
                self.assertTrue(
                    action.recover_condition_question(
                        reply, ordinary, extract.read(ordinary).text
                    )
                )


class TimeCheckTests(unittest.TestCase):
    def check(self, query, plan, state=None):
        request = TurnRequest(query=query, state=state or SearchState())
        text = extract.read(request).text
        calendar = extract.read_value(text.calendar)
        inputs = PlanningInputs(
            PlanRequest(query=calendar.query, state=request.state),
            calendar,
            text,
        )

        def response(status, message, *, reason):
            return TurnResponse(
                status=status,
                message=message,
                reason=reason,
                state=request.state,
                revision="test",
            )

        return time.check_time(
            plan,
            request,
            inputs,
            None,
            response,
            ConditionLimits(),
            lambda _: "omitted time",
            lambda *_: "omitted date",
        )

    def test_literal_date_replaces_proposed_bounds(self):
        for query in (
            "Salt marsh surveys for April 2021",
            "鹽沼植被調查，2021 年 4 月",
        ):
            with self.subTest(query=query):
                plan = search_plan(
                    time_op="set", time=Interval(start="2018", end="2018")
                )
                checked = self.check(query, plan)
                self.assertEqual(checked.outcomes, (ConditionOutcome.FILTER,))
                self.assertEqual(
                    checked.plan.time, Interval(start="2021-04", end="2021-04")
                )

    def test_unsupported_time_wording_leaves_previous_filter(self):
        state = SearchState(
            topic="salt marsh surveys",
            time=Interval(start="2018", end="2019"),
        )
        plan = search_plan(action="refine", topic=None)
        for query in ("over the past three months", "近三個月"):
            with self.subTest(query=query):
                checked = self.check(query, plan, state)
                self.assertEqual(
                    checked.outcomes,
                    (
                        ConditionOutcome.KEEP_PREVIOUS,
                        ConditionOutcome.DROPPED_WITH_NOTICE,
                    ),
                )
                self.assertEqual(checked.plan.time_op, "keep")
                self.assertEqual(checked.notices, ["omitted time"])

    def test_independent_search_can_start_without_dates_or_keep_them(self):
        state = SearchState(
            topic="salt marsh surveys",
            time=Interval(start="2021", end="2021"),
        )
        plan = search_plan(topic="dune transects")
        for query, outcome, interval in (
            ("Find dune transects", ConditionOutcome.NONE, None),
            ("請找沙丘樣線", ConditionOutcome.NONE, None),
            (
                "Find dune transects and keep the dates",
                ConditionOutcome.KEEP_PREVIOUS,
                state.time,
            ),
            (
                "改查沙丘樣線，保留時間",
                ConditionOutcome.KEEP_PREVIOUS,
                state.time,
            ),
        ):
            with self.subTest(query=query):
                checked = self.check(query, plan, state)
                self.assertEqual(checked.outcomes, (outcome,))
                self.assertEqual(checked.plan.apply(state).time, interval)
                self.assertEqual(checked.notices, [])

    def test_explicit_clear_removes_the_committed_filter(self):
        state = SearchState(
            topic="salt marsh surveys",
            time=Interval(start="2021", end="2021"),
        )
        plan = search_plan(action="refine", topic=None, time_op="clear")
        for query in ("Clear the dates", "取消時間限制"):
            with self.subTest(query=query):
                checked = self.check(query, plan, state)
                self.assertEqual(checked.outcomes, (ConditionOutcome.CLEARED,))
                self.assertIsNone(checked.plan.apply(state).time)
                self.assertEqual(checked.notices, [])

    def test_omission_can_accompany_a_new_filter(self):
        checked = self.check(
            "Find harbor tides collected recently or from 2017 to 2019.",
            search_plan(topic="harbor tides"),
        )
        self.assertEqual(
            checked.outcomes,
            (ConditionOutcome.FILTER, ConditionOutcome.DROPPED_WITH_NOTICE),
        )
        self.assertIsNotNone(checked.plan.time)
        self.assertEqual(checked.notices, ["omitted time"])

    def test_dropped_time_without_a_filter(self):
        checked = self.check("Exclude 2025 to 2024 H1", search_plan())
        self.assertEqual(
            checked.outcomes, (ConditionOutcome.DROPPED_WITH_NOTICE,)
        )
        self.assertIsNone(checked.plan.time)
        self.assertEqual(checked.notices, ["omitted date"])
