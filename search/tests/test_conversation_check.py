"""Exercise conversation checks with synthetic turns."""

import unittest
from unittest.mock import patch

from search.api.conversation import extract
from search.api.conversation.check import action, time
from search.api.conversation.contract import (
    Interval,
    PlanRequest,
    SearchState,
    TurnPlan,
    TurnRequest,
    TurnResponse,
)
from search.api.conversation.engine import ConditionLimits, PlanningInputs
from search.api.retrieval.engine import RetrievalEngine
from search.catalog.regions import lookup_query_place
from search.tests.fixtures import PLAN, ConversationHTTPFixture, include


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
                checked, notices = self.check(query, plan)
                self.assertEqual([], notices)
                self.assertEqual(
                    checked.time, Interval(start="2021-04", end="2021-04")
                )

    def test_unsupported_time_wording_leaves_previous_filter(self):
        state = SearchState(
            topic="salt marsh surveys",
            time=Interval(start="2018", end="2019"),
        )
        plan = search_plan(action="refine", topic=None)
        for query in ("over the past three months", "近三個月"):
            with self.subTest(query=query):
                checked, notices = self.check(query, plan, state)
                self.assertEqual(checked.time_op, "keep")
                self.assertEqual(notices, ["omitted time"])


class SwitchGroundingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ConversationHTTPFixture(self)
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def turn(self, query, state, **proposal):
        self.fixture.backend.calls.clear()
        self.fixture.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            **proposal,
        }
        reply = self.fixture.turn(query=query, state=state)
        self.assertEqual(200, reply.status_code, reply.text)
        operations = self.fixture.backend.calls
        self.assertIn("conversation_plan", [op for op, _, _ in operations])
        result = reply.json()
        self.assertEqual("ok", result["status"], result)
        retrieval = next(p for op, p, _ in operations if op == "retrieve")
        return result, retrieval

    def test_new_subject_preserves_requested_prior_conditions(self):
        state = {
            "topic": "屋頂雨水收集紀錄",
            "time": {"start": "1994", "end": "1994"},
            "formats": {"mode": "any", "include": ["PDF"], "exclude": ["ZIP"]},
            "place": "county:67000",
        }
        keep = {"operation": "keep", "source": "previous"}
        result, retrieval = self.turn(
            "接下來查地下蓄水槽容量。沿用剛才的年份和檔案類型。地區也沿用。",
            state,
            decisions={
                "subject": {**keep, "text": "topic"},
                "time": {**keep, "text": "time"},
                "format": {**keep, "text": "formats"},
                "place": {
                    "operation": "keep",
                    "source": "turn",
                    "text": "地區也沿用",
                },
            },
        )
        self.assertEqual("new_search", result["plan"]["action"])
        self.assertEqual("地下蓄水槽容量", result["state"]["topic"])
        self.assertEqual(state["time"], result["state"]["time"])
        self.assertEqual(state["formats"], result["state"]["formats"])
        self.assertEqual(state["place"], result["state"]["place"])
        self.assertNotIn("屋頂雨水收集", retrieval["query"])

    def test_new_subject_keeps_the_proposed_file_edit(self):
        result, retrieval = self.turn(
            "Next, look for dock ladder inspections. Use CSV files.",
            {"topic": "harbor dredging costs"},
            topic="harbor dredging costs",
            topic_zh="港口疏浚費用",
            formats=include("CSV"),
        )
        self.assertEqual("dock ladder inspections", result["state"]["topic"])
        self.assertEqual(["CSV"], result["state"]["formats"]["include"])
        self.assertIsNone(result["plan"]["topic_zh"])
        self.assertNotIn("harbor dredging", retrieval["query"])
        self.assertIn("formats", retrieval["conditions"])

    def test_new_subject_with_date_clear_and_spreadsheet(self):
        result, retrieval = self.turn(
            "把主題轉到備用發電機噪音。取消先前的日期限制，只要試算表。",
            {
                "topic": "1985年抽水泵功率",
                "time": {"start": "1985", "end": "1985"},
            },
            formats=include("CSV", "XLSX"),
        )
        self.assertEqual("備用發電機噪音", result["state"]["topic"])
        self.assertIsNone(result["state"]["time"])
        self.assertNotIn("1985", retrieval["query"])
        self.assertEqual(
            ["CSV", "XLSX"], result["state"]["formats"]["include"]
        )

    def test_locality_replaces_topic_and_active_area_on_recovery(self):
        (tainan,) = lookup_query_place("臺南市")
        (kaohsiung,) = lookup_query_place("高雄市")
        result, retrieval = self.turn(
            "同類設施請查高雄市的清冊。",
            {"topic": "臺南市的公園長椅清冊", "place": f"county:{tainan}"},
            action="clarify",
            reason="location_not_supported",
        )
        self.assertEqual("高雄市的公園長椅清冊", result["state"]["topic"])
        self.assertEqual(f"county:{kaohsiung}", result["state"]["place"])
        self.assertEqual(
            f"county:{kaohsiung}", result["state"]["place_anchor"]["key"]
        )
        self.assertNotIn("臺南", retrieval["query"])
        self.assertIn("place", retrieval["conditions"])

    def test_unresolved_locality_replaces_the_old_topic_locality(self):
        result, retrieval = self.turn(
            "第二份採青梭區 1999 年的街道修繕費用，只要試算表。",
            {"topic": "1990 年的銀簧區的街道修繕費用"},
            formats=include("CSV", "XLSX"),
        )
        self.assertIn("青梭區", result["state"]["topic"])
        self.assertNotIn("銀簧區", retrieval["query"])
        self.assertEqual("1999", result["state"]["time"]["start"])
        self.assertEqual(
            ["CSV", "XLSX"], result["state"]["formats"]["include"]
        )

    def test_locality_preserves_a_shared_english_subject(self):
        result, retrieval = self.turn(
            "Same logs in Cinder County.",
            {"topic": "trail repair logs in Slate County"},
            topic="trail repair logs in Slate County",
        )
        self.assertEqual(
            "trail repair logs in Cinder County", result["state"]["topic"]
        )
        self.assertNotIn("Slate County", retrieval["query"])

    def test_current_topic_proposal_remains_intact(self):
        result, _ = self.turn(
            "接下來查劇場座位配置。",
            {"topic": "運動場照明"},
            action="new_search",
            topic="劇場座位配置 平面圖",
        )
        self.assertEqual("劇場座位配置 平面圖", result["state"]["topic"])
