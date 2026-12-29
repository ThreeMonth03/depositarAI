"""Check HTTP replies when planning or retrieval fails."""

import asyncio
import json
from unittest.mock import patch

from depositarai.api.conversation import context, planning
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.catalog.query import normalize_query
from tests.support.conversation_http import CLOCK
from tests.support.dataset_fixtures import PLAN, ConversationFixture
from tests.support.dataset_fixtures import formats as format_state

from .fixtures import CENSUS, WATERBIRDS, PlannerHTTPCase


class ConversationHTTPTests(PlannerHTTPCase):
    def test_a_reply_outside_the_schema_is_searched_plainly(self):
        for extras in (
            {"formats": {"include": ["CSV"]}},
            {"time": {"start": "2020", "end": "2021"}},
            {"kind": "off_topic"},
            {"roles": {"CSV": "start"}},
        ):
            with self.subTest(extras=extras):
                self.backend.calls.clear()
                self.backend.plan = {**PLAN, **extras, "outside_schema": True}
                value = self.send(query="找氣候 CSV").json()
                self.assert_searched_plainly(value, "找氣候 CSV")

    def assert_searched_plainly(self, value, query):
        self.assertEqual(
            ("degraded", "plan_unavailable"),
            (value["status"], value["reason"]),
        )
        self.assertIsNone(value["plan"])
        self.assertEqual(SearchState(topic=query).model_dump(), value["state"])
        self.assertIsNotNone(value["search"])
        self.assertEqual(
            ["scope", "conversation_plan", "conversation_plan", "retrieve"],
            [op for op, _, _ in self.backend.calls],
        )
        first, second = (
            payload["second_try"]
            for operation, payload, _ in self.backend.calls
            if operation == "conversation_plan"
        )
        self.assertEqual((None, "unusable"), (first, second))
        retrieval = self.backend.calls[-1][1]
        self.assertEqual(normalize_query(query), retrieval["query"])
        self.assertEqual({}, retrieval["conditions"])

    def test_failures_do_not_commit_plan(self):
        for stage, planned in (
            ("scope", False),
            ("retrieve", True),
            ("condition_states", True),
        ):
            self.backend.fail = stage
            self.backend.plan = {**PLAN, "roles": {"2025 年": "include"}}
            response = self.send(
                query="2025 年的氣候", state={"topic": "河川"}
            )
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["state"]["topic"], "河川")
            self.assertNotIn("private error", response.text)
            # A failure after the plan applied reports it, uncommitted.
            self.assertEqual(planned, response.json()["plan"] is not None)

    def test_a_failed_planner_call_searches_the_original_text_plainly(self):
        query = "找不是台北的空氣品質資料，也不要 2020 年以前的"
        self.backend.plan = {"error": "planner_incomplete"}
        with self.assertLogs(
            "depositarai.api.conversation", "WARNING"
        ) as logs:
            value = self.send(query=query).json()
        self.assertEqual(
            json.loads(logs.records[0].getMessage())["cause"],
            "unreadable reply",
        )
        self.assert_searched_plainly(value, query)

    def test_a_failed_planner_call_keeps_the_search_in_force(self):
        # A plain search would make "same places as before" the subject.
        state = SearchState(topic="河川", formats=format_state(["CSV"]))
        self.backend.plan = {"error": "planner_incomplete"}
        for query in ("地點跟前面一樣", "same places as before", "改查野薑花"):
            with self.subTest(query=query):
                self.backend.calls.clear()
                with self.assertLogs("depositarai.api.conversation"):
                    reply = self.send(query=query, state=state.model_dump())
                self.assertEqual(503, reply.status_code)
                value = reply.json()
                self.assertEqual("unavailable", value["status"])
                self.assertEqual(state.model_dump(), value["state"])
                self.assertIn("搜尋條件沒有改變", value["message"])
                self.assertNotIn(
                    "retrieve", [op for op, _, _ in self.backend.calls]
                )

    def test_the_log_says_why_there_is_no_plan(self):
        copied = {"kind": "refine", "topic": CENSUS}
        broken = {"error": "planner_incomplete"}
        for first, retry_s, cause in (
            ([copied], 999, "topic from elsewhere"),
            ([{"kind": "unsafe"}], 999, "refused beside titles"),
            ([copied, broken], 0, "unreadable reply"),
        ):
            with (
                self.subTest(cause=cause),
                patch.object(planning, "MIN_RETRY_S", retry_s),
                self.assertLogs(context.LOGGER, "WARNING") as logs,
            ):
                value, _ = self.planned_turn("只要冬天的鳥", *first)
                self.assertEqual("unavailable", value["status"])
                self.assertEqual(WATERBIRDS["topic"], value["state"]["topic"])
                self.assertEqual(
                    json.loads(logs.records[0].getMessage())["cause"], cause
                )

    def test_a_reply_outside_the_schema_still_ends_a_follow_up(self):
        state = SearchState(topic="水鳥", formats=format_state(["CSV"]))
        self.backend.plan = {
            "kind": "refine",
            "topic": "火山",
            "place": "x",
            "outside_schema": True,
        }
        with self.assertLogs("depositarai.api.conversation"):
            reply = self.send(query="只要冬天的", state=state.model_dump())
        self.assertEqual(503, reply.status_code)
        self.assertEqual(state.model_dump(), reply.json()["state"])

    def test_plain_search_without_room_after_a_failed_plan_is_unavailable(
        self,
    ):
        # The turn already ran, so it must not answer busy.
        backend = ConversationFixture()
        backend.plan = {"error": "planner_invalid_output"}
        engine = ConversationEngine(self.settings, backend)
        engine.search.plain_slots.used = engine.search.plain_slots.capacity
        with self.assertLogs("depositarai.api.conversation", "WARNING"):
            result = asyncio.run(
                engine.turn(TurnRequest(query="氣候", context=CLOCK), "full")
            )
        self.assertEqual(("unavailable", None), (result.status, result.search))
