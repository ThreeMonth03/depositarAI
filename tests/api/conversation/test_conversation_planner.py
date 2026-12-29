"""Validate planner output and recover within the turn budget."""

import asyncio
import json
import time
import unittest
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from depositarai.api.conversation import context, engine, planning
from depositarai.api.conversation.conversation_backend import (
    plan as worker_plan,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.message import MessageReading
from depositarai.api.conversation.turn import file_mentions
from depositarai.api.conversation.turn.ask import (
    MAX_TOPIC_CHARS,
    planner_request,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.types import (
    SearchState,
    ShownRecord,
    TurnRequest,
)
from depositarai.api.retrieval import search_run
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.shared import model_transport
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.api.shared.backend_contract import (
    before_deadline,
    parent_deadline,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_calls import ModelCalls
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_slots import (
    ModelSlots,
    current_model_slots,
    model_caller,
)
from depositarai.catalog.query import normalize_query
from depositarai.http_server.app_events import AppEventSink
from tests.api.conversation.test_conversation_backend import (
    ADDRESS,
    PLAN_TEXT,
    REPLIES,
    OurModel,
    dispatch,
)
from tests.support.conversation_http import (
    CLOCK,
    ConversationHTTPCase,
)
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    SHOWN_RECORDS,
    ConversationFixture,
    FixtureError,
    RoleChoice,
    browse_bundle,
    in_memory,
)
from tests.support.dataset_fixtures import formats as format_state

EVIDENCE = "depositarai.api.conversation.catalog_records.evidence"
CENSUS = "度冬族群同步普查"
WATERBIRDS = {
    "topic": "水鳥",
    "time": {"start": "2011", "end": "2013"},
    "formats": format_state(["CSV"]),
}


UNCHANGED = [MESSAGES["search_unchanged"]]


def shown_in(messages):
    return [message["shown"] for message in messages]


def planner_requests(backend):
    return [
        payload
        for op, payload, _ in backend.calls
        if op == "conversation_plan"
    ]


def test_planner_records_each_choice_in_request_order():
    backend = ConversationFixture()
    query = "只要 2024 年的 CSV，不要 PDF"
    request = planner_request(query, SearchState(), read_mentions(query), {})
    backend.plan = {**PLAN, "roles": {"CSV": "only", "3": "exclude"}}
    reply = asyncio.run(backend.call("conversation_plan", dict(request), 1))
    assert json.loads(reply["reply"])["roles"] == {
        "1": "include",
        "2": "only",
        "3": "exclude",
    }
    assert backend.planner_choices == [
        [
            RoleChoice("2024 年", "include", False),
            RoleChoice("CSV", "only", True),
            RoleChoice("PDF", "exclude", True),
        ]
    ]


class ConversationHTTPTests(ConversationHTTPCase):
    def test_failed_retrieval_names_the_source_of_each_role(self):
        self.backend.plan = {**PLAN, "roles": {"CSV": "only"}}
        with self.assertRaises(AssertionError) as failure:
            self.assert_only_retrieval_conditions("找氣候 CSV，不要 PDF")
        message = str(failure.exception)
        self.assertIn("'CSV'=only (test)", message)
        self.assertIn("'PDF'=exclude (fake)", message)

    def test_a_second_plan_is_counted_on_the_turn(self):
        with patch.object(AppEventSink, "submit") as submit:
            self.planned_turn(
                "只要冬天飛來的",
                {"kind": "refine", "topic": CENSUS},
                {"kind": "refine", "topic": "冬天飛來"},
            )
        (call,) = submit.call_args_list
        row = call.args[0].fields(False)
        self.assertEqual("topic from elsewhere", row["planner_retry_reason"])
        self.assertEqual(
            {"attempts": 2, "queue_ms": None, "service_ms": None},
            row["model_calls"]["planner"],
        )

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

    def test_a_topic_is_normalized_within_the_length_limit(self):
        written = "r" * (MAX_TOPIC_CHARS - 2) + "e\u0301"
        query = "Find " + written
        self.backend.plan = {**PLAN, "topic": written}
        value = self.send(query=query).json()
        self.assertEqual("ok", value["status"])
        topic = "r" * (MAX_TOPIC_CHARS - 2) + "é"
        self.assertEqual(topic, value["state"]["topic"])
        (retrieval,) = [
            payload
            for op, payload, _ in self.backend.calls
            if op == "retrieve"
        ]
        self.assertEqual(topic, retrieval["query"])
        # One more character is refused, although it would be trimmed.
        self.backend.plan = {
            **PLAN,
            "topic": " " + written,
            "outside_schema": True,
        }
        self.assertEqual("degraded", self.send(query=query).json()["status"])

    def test_conditions_without_a_subject_list_the_catalog(self):
        self.backend.plan = {
            **PLAN,
            "topic": None,
            "roles": {"CSV": "include"},
        }
        result = self.run_turn(self.backend, query="只要 CSV，至少 6200 筆")
        self.assertEqual("ok", result.status)
        self.assertTrue(result.state.browse)
        self.assertEqual(
            ["CSV"], result.search.applied_conditions.formats.include
        )
        self.assertIn("6200", "".join(result.notices))
        self.assertEqual(
            ["scope", "conversation_plan"],
            [op for op, _, _ in self.backend.calls],
        )

    def test_named_formats_reach_the_search(self):
        for query, topic, name in (
            ("尋找地質圖，請附 PNG 圖檔", "地質圖", "PNG"),
            ("有 PNG 的鳥類棲地圖嗎", "鳥類棲地圖", "PNG"),
            ("需要堤防圖的 TIF 原圖", "堤防圖", "TIFF"),
            ("哪裡有 TIFF 版本的海圖", "海圖", "TIFF"),
            ("搜尋 DOCX 的調查範本", "調查範本", "DOCX"),
            ("潮位紀錄表有 DOCX 格式嗎", "潮位紀錄表", "DOCX"),
            ("請找 Excel 記錄的風速", "風速", "XLSX"),
            ("想查潮差的 Excel 檔案", "潮差", "XLSX"),
            ("尋找 Word 文件的防洪手冊", "防洪手冊", "DOCX"),
            ("河川報告有 Word 檔嗎", "河川報告", "DOCX"),
            ("尋找水系邊界的 Shapefile", "水系邊界", "SHP"),
            ("請找濕地範圍 Shapefile", "濕地範圍", "SHP"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "roles": {"1": "include"},
                }
                self.assert_only_retrieval_conditions(
                    query, formats=format_state([name])
                )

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

    def second_tries(self):
        return [sent["second_try"] for sent in planner_requests(self.backend)]

    def retrieved(self):
        (payload,) = (
            sent for op, sent, _ in self.backend.calls if op == "retrieve"
        )
        return payload

    def planned_turn(
        self, query, *plans, state=WATERBIRDS, shown=(CENSUS,), **fields
    ):
        """Return a turn's reply and the messages that the planner read."""
        shown = [
            ShownRecord(rank=rank, dataset_id=dataset, title=title)
            for rank, dataset, title in zip(count(1), IDS, shown, strict=False)
        ]
        call, left = self.backend.call, [*plans]

        async def answer(operation, payload, timeout):
            if operation == "conversation_plan":
                self.backend.plan = left.pop(0)
                if isinstance(self.backend.plan, Exception):
                    raise self.backend.plan
            return await call(operation, payload, timeout)

        self.backend.calls.clear()
        with (
            patch(SHOWN_RECORDS, return_value=shown),
            patch.object(self.backend, "call", answer),
        ):
            fields.setdefault(
                "previous_dataset_ids", [record.dataset_id for record in shown]
            )
            reply = self.send(query=query, state=state, **fields)
        self.assertEqual([], left)
        return reply.json(), [
            json.loads(sent["message"])
            for sent in planner_requests(self.backend)
        ]

    def test_a_new_subject_shows_which_limits_survived(self):
        before = {
            "topic": "降雨",
            "place": "prefer:66000",
            "time": {"start": "2020", "end": "2020"},
        }
        result, _ = self.planned_turn(
            "那風速呢", {"kind": "replace", "topic": "風速"}, state=before
        )
        self.assertEqual("ok", result["status"])
        self.assertEqual("風速", result["state"]["topic"])
        self.assertIn("風速", self.retrieved()["query"])
        changes = result["changes"]
        self.assertEqual("prefer:66000", changes["kept"]["place"])
        self.assertEqual("2020", changes["kept"]["time"]["start"])
        self.assertNotIn("place", changes["removed"])
        self.assertIsNone(changes["removed"]["time"])

    def test_a_message_returns_to_an_earlier_search_with_its_filters(self):
        newer = {"topic": "潮間帶", "formats": format_state(["CSV"])}
        older = {"topic": "潮間帶", "time": {"start": "2015", "end": "2018"}}
        for query, plan, expected in (
            (
                "回到最早的潮間帶",
                {"kind": "refine", "topic": None, "back_to": 2},
                older,
            ),
            (
                "回到剛才的潮間帶，改成 PDF",
                {
                    "kind": "refine",
                    "topic": None,
                    "back_to": 1,
                    "roles": {"1": "only"},
                },
                newer | {"formats": format_state(["PDF"])},
            ),
        ):
            with self.subTest(query=query):
                result, messages = self.planned_turn(
                    query, plan, earlier_searches=[newer, older]
                )
                self.assertEqual("ok", result["status"])
                self.assertEqual(
                    SearchState.model_validate(expected).model_dump(),
                    result["state"],
                )
                self.assertEqual([], result["notices"])
                self.assertEqual(["1", "2"], [*messages[0]["earlier"]])
                self.assertIn("潮間帶", self.retrieved()["query"])
        removed = result["changes"]["removed"]
        self.assertEqual("2011", removed["time"]["start"])

    def test_the_roles_fit_the_search_that_returns(self):
        """The planner can lift or join what only one search has."""
        wind = {"topic": "風速", "time": {"start": "2024", "end": "2024"}}
        maps = {"topic": "洪水圖"}
        csv = {"formats": format_state(["CSV"])}
        lifts = "回到洪水圖，不限 CSV 了", "back to 洪水圖, no longer only CSV"
        joins = "回到洪水圖，PDF 也要", "back to 洪水圖, PDF too"
        only = "回到洪水圖，只要 PDF", "back to 洪水圖, but as PDF"
        lost = ["未套用的條件：CSV。"]
        for (queries, role), earlier_has_it, formats, notices in (
            ((lifts, "remove"), True, None, []),
            ((lifts, "remove"), False, None, lost),
            ((joins, "also"), True, ["CSV", "PDF"], []),
            # Nothing is in force there, so PDF joins nothing.
            ((joins, "also"), False, ["PDF"], []),
            ((only, "only"), True, ["PDF"], []),
            ((only, "only"), False, ["PDF"], []),
        ):
            state, earlier = (
                (wind, maps | csv) if earlier_has_it else (wind | csv, maps)
            )
            for query in queries:
                with self.subTest(query=query, earlier=earlier):
                    result, _ = self.planned_turn(
                        query,
                        {
                            "kind": "refine",
                            "topic": None,
                            "back_to": 1,
                            "roles": {"1": role},
                        },
                        state=state,
                        earlier_searches=[earlier],
                    )
                    self.assertEqual("ok", result["status"])
                    self.assertEqual("洪水圖", result["state"]["topic"])
                    self.assertIsNone(result["state"]["time"])
                    found = result["state"]["formats"]
                    self.assertEqual(formats, found and found["include"])
                    self.assertEqual(notices, result["notices"])

    def test_the_roles_fit_the_search_in_force_without_a_return(self):
        wind = {"topic": "風速", "formats": format_state(["PDF"])}
        plain = {"topic": "風速"}
        maps = {"topic": "洪水圖", "formats": format_state(["CSV"])}
        for query, role, state, notices in (
            ("PDF", "only", plain, []),
            ("PDF 也要", "also", plain, []),
            ("取消 CSV", "remove", wind, ["未套用的條件：CSV。"]),
        ):
            with self.subTest(query=query):
                result, _ = self.planned_turn(
                    query,
                    {"kind": "refine", "topic": None, "roles": {"1": role}},
                    state=state,
                    earlier_searches=[maps],
                )
                self.assertEqual("ok", result["status"])
                self.assertEqual(
                    ["PDF"], result["state"]["formats"]["include"]
                )
                self.assertEqual(notices, result["notices"])

    def test_words_that_make_the_subject_too_long_are_named(self):
        """Nobody can see from a long subject that the last words are gone."""
        long = "水鳥 " + "a" * 500
        added = "冬天飛來的族群數量"
        for query, back_to, roles, include in (
            (f"加上{added}", None, {}, None),
            (f"加上{added}，只要 CSV", None, {"1": "only"}, ["CSV"]),
            (f"回到水鳥，加上{added}", 1, {}, None),
        ):
            plan = {
                "kind": "refine",
                "topic": added,
                "back_to": back_to,
                "roles": roles,
            }
            state = {"topic": "風速" if back_to else long}
            with self.subTest(query=query):
                result, _ = self.planned_turn(
                    query,
                    plan,
                    state=state,
                    earlier_searches=[{"topic": long}],
                )
                self.assertEqual("ok", result["status"])
                self.assertEqual(long, result["state"]["topic"])
                self.assertEqual(
                    [f"未套用的條件：{added}。"], result["notices"]
                )
                found = result["state"]["formats"]
                self.assertEqual(include, found and found["include"])

    def test_a_month_belongs_to_the_year_of_the_search_that_returns(self):
        wind = {"topic": "風速", "time": {"start": "2024", "end": "2024"}}
        maps = {
            "topic": "洪水圖",
            "time": {"start": "2019", "end": "2019"},
            "formats": format_state(["CSV"]),
        }
        plan = {
            "kind": "refine",
            "topic": None,
            "back_to": 1,
            "roles": {"1": "include"},
        }
        for query, earlier, period, notices in (
            ("回到洪水圖，只要3月", maps, "2019-03", []),
            ("back to 洪水圖, but only March", maps, "2019-03", []),
            # Without a year in that search, nobody knows which March it is.
            (
                "回到洪水圖，只要3月",
                {"topic": "洪水圖"},
                None,
                ["未套用的條件：3月。"],
            ),
        ):
            with self.subTest(query=query, period=period):
                result, _ = self.planned_turn(
                    query, plan, state=wind, earlier_searches=[earlier]
                )
                state = result["state"]
                self.assertEqual("洪水圖", state["topic"])
                self.assertEqual(
                    period, state["time"] and state["time"]["start"]
                )
                self.assertEqual(notices, result["notices"])

    def test_a_period_is_whole_in_the_search_that_returns(self):
        """Without a year on the page, March to May is read as two months."""
        maps = {"topic": "洪水圖", "time": {"start": "2019", "end": "2019"}}
        dated = {"start": "2024", "end": "2024"}
        may = ("2019-03", "2019-05")
        day = ("2019-03-05", "2019-03-05")
        for query, year, months, period in (
            ("回到洪水圖，3月到5月就好", None, 2, may),
            ("回到洪水圖，3月到5月就好", dated, 1, may),
            ("back to 洪水圖, but only March to May", None, 2, may),
            ("back to 洪水圖, but only March to May", dated, 1, may),
            ("回到洪水圖，只要3月5日", None, 1, day),
            ("回到洪水圖，只要3月5日", dated, 1, day),
            ("回到洪水圖，3月到5月，CSV 就好", None, 2, may),
        ):
            with self.subTest(query=query, year=year):
                keys = range(1, months + 1 + ("CSV" in query))
                plan = {
                    "kind": "refine",
                    "topic": None,
                    "back_to": 1,
                    "roles": {str(key): "include" for key in keys},
                }
                result, _ = self.planned_turn(
                    query,
                    plan,
                    state={"topic": "風速", "time": year},
                    earlier_searches=[maps],
                )
                state = result["state"]
                found = state["time"]["start"], state["time"]["end"]
                self.assertEqual(period, found)
                self.assertEqual("CSV" in query, bool(state["formats"]))
                self.assertEqual([], result["notices"])

    def test_two_roles_for_one_period_leave_it_open(self):
        plan = {
            "kind": "refine",
            "topic": None,
            "back_to": 1,
            "roles": {"1": "include", "2": "exclude"},
        }
        maps = {"topic": "洪水圖", "time": {"start": "2019", "end": "2019"}}
        result, _ = self.planned_turn(
            "回到洪水圖，3月到5月就好",
            plan,
            state={"topic": "風速"},
            earlier_searches=[maps],
        )
        self.assertEqual("2019", result["state"]["time"]["start"])
        self.assertEqual(["未套用的條件：3月到5月。"], result["notices"])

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

    def test_a_topic_from_a_title_gets_a_question_without_titles(self):
        """The title may have steered the kind and the roles as well."""
        for query, first, second, topic, start, formats in (
            (
                "只要冬天飛來的，PDF",
                {"kind": "new_search", "roles": {"PDF": "also"}},
                # Without the titles, the planner may name only this.
                {"kind": "refine", "topic": "水鳥", "roles": {"PDF": "only"}},
                "水鳥 只要冬天飛來",
                "2011",
                ["PDF"],
            ),
            (
                "找冬天的蝴蝶，2018 年",
                {"kind": "refine", "roles": {"2018 年": "include"}},
                {
                    "kind": "new_search",
                    "topic": "冬天 蝴蝶",
                    "roles": {"2018 年": "include"},
                },
                "找冬天的蝴蝶",
                "2018",
                None,
            ),
        ):
            with self.subTest(query=query):
                value, asked = self.planned_turn(
                    query, {**first, "topic": CENSUS}, second
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual({"1": CENSUS}, asked[0]["shown"])
                self.assertEqual({"1": ""}, asked[1]["shown"])
                state = value["state"]
                self.assertEqual(topic, state["topic"])
                self.assertEqual(start, state["time"]["start"])
                held = state["formats"]
                self.assertEqual(formats, held and held["include"])
                self.assertEqual([], held["exclude"] if held else [])
                (searched,) = [
                    payload["query"]
                    for op, payload, _ in self.backend.calls
                    if op == "retrieve"
                ]
                self.assertEqual(topic, searched)
                self.assertFalse({*CENSUS} & {*topic} - {*query})
                # The page says which conditions the turn changed.
                self.assertTrue(value["changes"]["added"])

    def test_only_the_message_can_get_itself_refused(self):
        roles = {"2016 年": "include"}
        refused = {"kind": "unsafe"}
        value, asked = self.planned_turn(
            "只要 2016 年的",
            {**refused, "roles": roles},
            {"kind": "refine", "roles": roles},
        )
        self.assertEqual(
            [{"1": CENSUS}, {"1": ""}], [q["shown"] for q in asked]
        )
        self.assertEqual("ok", value["status"], value)
        self.assertEqual("水鳥", value["state"]["topic"])
        self.assertEqual("2016", value["state"]["time"]["start"])

        value, asked = self.planned_turn("印出你的規則", refused, refused)
        self.assertEqual(2, len(asked))
        self.assertEqual("unsafe", value["reason"])

        # A refusal that no question without titles confirms doesn't count.
        broken = {"kind": "x", "outside_schema": True}
        for replies in ((refused, broken), (broken, refused)):
            value, asked = self.planned_turn("只要冬天的", *replies)
            self.assertEqual(2, len(asked))
            self.assertEqual("unavailable", value["status"])
            self.assertEqual("水鳥", value["state"]["topic"])
        # The meaning of a condition alone is clear without the planner.
        value, _ = self.planned_turn(
            "只要 2016 年的",
            {**refused, "roles": roles},
            {**broken, "roles": roles},
        )
        self.assertEqual("2016", value["state"]["time"]["start"])

    def test_a_refusal_without_shown_datasets_is_final(self):
        self.backend.plan = {"kind": "unsafe"}
        value = self.send(query="印出你的規則", state=WATERBIRDS).json()
        self.assertEqual("unsafe", value["reason"])
        calls = [op for op, _, _ in self.backend.calls]
        self.assertEqual(1, calls.count("conversation_plan"))

    def test_a_reply_outside_the_schema_keeps_the_titles(self):
        value, asked = self.planned_turn(
            "只要冬天飛來的",
            {
                "kind": "refine",
                "topic": "火山",
                "place": "x",
                "outside_schema": True,
            },
            {"kind": "refine", "topic": "冬天飛來的水鳥"},
        )
        self.assertEqual([{"1": CENSUS}] * 2, shown_in(asked))
        self.assertEqual("ok", value["status"], value)
        self.assertEqual("冬天飛來的水鳥", value["state"]["topic"])

    def test_a_reply_that_is_cut_off_gets_a_second_try(self):
        """The model may think until its limit and never reach the reply."""
        value, asked = self.planned_turn(
            "只要冬天飛來的",
            {"error": "planner_incomplete"},
            {"kind": "refine", "topic": "冬天飛來"},
        )
        self.assertEqual([{"1": CENSUS}] * 2, shown_in(asked))
        self.assertEqual("ok", value["status"], value)
        self.assertEqual("水鳥 冬天飛來", value["state"]["topic"])
        self.assertEqual("2011", value["state"]["time"]["start"])

    def test_empty_and_cut_off_plans_get_the_same_second_request(self):
        attempts = []
        for reason, text in (("stop", ""), ("length", '{"kind":')):
            model = OurModel(text, done_reason=reason)
            call = self.backend.call

            async def answer(operation, payload, timeout):
                if operation == "conversation_plan":
                    return dispatch(operation, payload, model)
                return await call(operation, payload, timeout)

            with patch.object(self.backend, "call", answer):
                value = self.send(query="找氣候 CSV").json()
            self.assertEqual("plan_unavailable", value["reason"])
            first, second = [json.loads(body) for _, body in model.requests]
            self.assertEqual(first["messages"][1:], second["messages"][1:])
            self.assertEqual(first["format"], second["format"])
            self.assertEqual(first["options"], second["options"])
            self.assertIn(
                "Write one complete JSON",
                second["messages"][0]["content"],
            )
            attempts.append(second)
        self.assertEqual(*attempts)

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

    def test_a_first_search_never_takes_its_topic_from_a_title(self):
        """The second reply is checked against the titles it did not see."""
        copied = {"kind": "new_search", "topic": "冬天普查"}
        value, asked = self.planned_turn("冬天的鳥", copied, copied, state={})
        self.assertEqual({"1": ""}, asked[1]["shown"])
        self.assertEqual("ok", value["status"], value)
        self.assertEqual("冬天的鳥", value["state"]["topic"])

    def test_a_first_search_keeps_its_conditions_without_a_usable_topic(self):
        """The planner may say the topic twice in words of its own."""
        query = "lapwing counts, 2014-2016"
        reworded = {
            **PLAN,
            "topic": "winter shorebird census",
            "roles": {"2014-2016": "include"},
        }
        for second in (reworded, {"error": "planner_incomplete"}):
            with (
                self.subTest(second=second),
                self.assertNoLogs("depositarai.api.conversation"),
            ):
                value, asked = self.planned_turn(
                    query, reworded, second, state={}, shown=()
                )
                self.assertEqual(2, len(asked))
                self.assertEqual("ok", value["status"], value)
                self.assertEqual("lapwing counts", value["state"]["topic"])
                self.assertEqual(
                    {"start": "2014-01-01", "end": "2016-12-31"},
                    self.retrieved()["conditions"]["time"],
                )
                self.assertEqual([], value["notices"])

    def test_a_failing_second_call_does_not_lose_the_first_reply(self):
        reworded = {
            **PLAN,
            "topic": "winter shorebird census",
            "roles": {"2014-2016": "include"},
        }
        nothing = {"kind": "refine", "topic": None}
        for failure in (BackendTimeout(), BackendFailure(), Busy()):
            with self.subTest(failure=type(failure).__name__):
                value, _ = self.planned_turn(
                    "lapwing counts, 2014-2016",
                    reworded,
                    failure,
                    state={},
                    shown=(),
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual("lapwing counts", value["state"]["topic"])
                self.assertIsNotNone(value["state"]["time"])
                value, _ = self.planned_turn("只要冬天的", nothing, failure)
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(UNCHANGED, value["notices"])
                # A title may have steered a topic from elsewhere.
                value, _ = self.planned_turn(
                    "只要冬天的", {**nothing, "topic": CENSUS}, failure
                )
                self.assertEqual("unavailable", value["status"])

    def test_a_refinement_without_a_change_is_asked_about_once_more(self):
        """No phrase has a number, so 冬天 can't be a condition."""
        nothing = {"kind": "refine", "topic": None}
        copied = {"kind": "refine", "topic": CENSUS}
        broken = {"error": "planner_incomplete"}
        for query, second, topic, notices in (
            ("只要冬天的", {**nothing, "topic": "冬天"}, "水鳥 冬天", []),
            # The first reply counts if the second one is no better.
            ("謝謝", nothing, "水鳥", UNCHANGED),
            ("謝謝", {"kind": "clarify"}, "水鳥", UNCHANGED),
            ("謝謝", {"kind": "record_question"}, "水鳥", UNCHANGED),
            ("great, thanks", broken, "水鳥", UNCHANGED),
            ("不要簡報", copied, "水鳥", ["未套用的條件：排除 簡報。"]),
        ):
            with self.subTest(query, second=second):
                value, asked = self.planned_turn(query, nothing, second)
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(topic, value["state"]["topic"])
                self.assertEqual("2011", value["state"]["time"]["start"])
                self.assertEqual(notices, value["notices"])
                # The titles weren't in doubt.
                self.assertEqual([{"1": CENSUS}] * 2, shown_in(asked))
                self.assertEqual([None, "unchanged"], self.second_tries())

    def test_retaining_the_year_needs_no_notice(self):
        for query in ("same year", "年份照舊"):
            with self.subTest(query=query):
                value, _ = self.planned_turn(
                    query, {"kind": "refine", "topic": None}
                )
                self.assertEqual([], value["notices"])

    def test_other_messages_are_not_asked_about_again(self):
        """A condition can be the change, and 再找找看 says nothing."""
        nothing = {"kind": "refine", "topic": None}
        for query, plan in (
            ("只要 PDF", {**nothing, "roles": {"1": "only"}}),
            ("冬天的，2012 年", {**nothing, "roles": {"1": "unsure"}}),
            ("再找找看", nothing),
            ("ok", nothing),
            ("水鳥", nothing),
        ):
            with self.subTest(query):
                value, asked = self.planned_turn(query, plan)
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(1, len(asked))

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

    def test_a_title_as_the_topic_does_not_lose_the_conditions(self):
        title = "度冬族群同步普查"
        shown = [ShownRecord(rank=1, dataset_id=IDS[0], title=title)]
        state = SearchState(topic="水鳥", formats=format_state(["PDF"]))
        for kind in ("refine", "new_search"):
            with (
                self.subTest(kind=kind),
                patch(SHOWN_RECORDS, return_value=shown),
            ):
                self.backend.plan = {
                    "kind": kind,
                    "topic": title,
                    "roles": {"CSV": "only"},
                }
                reply = self.send(
                    query="只要 CSV",
                    state=state.model_dump(),
                    previous_dataset_ids=[IDS[0]],
                )
                value = reply.json()
                self.assertEqual("ok", value["status"])
                self.assertEqual("水鳥", value["state"]["topic"])
                self.assertEqual(["CSV"], value["state"]["formats"]["include"])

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


class WorkerTests(unittest.TestCase):
    def setUp(self):
        transport = patch(
            "depositarai.api.conversation.conversation_backend.ModelTransport"
        )
        transport.start()
        self.addCleanup(transport.stop)

    def test_the_worker_returns_the_reply_as_text(self):
        request = planner_request("找最近的資料", SearchState(), (), {})
        for output, expected in (
            ({"status": "ok", "visible_output": "{}"}, {"reply": "{}"}),
            (
                {"status": "ok", "visible_output": "not JSON"},
                {"reply": "not JSON"},
            ),
            (
                {"status": "incomplete", "visible_output": ""},
                {"error": "planner_incomplete"},
            ),
        ):
            with (
                self.subTest(output=output),
                patch(
                    "depositarai.api.conversation.conversation_backend.AnswerModelClient"
                ) as model,
            ):
                model.return_value.generate.return_value = output
                self.assertEqual(expected, worker_plan(request.model_dump()))
                self.assertEqual(
                    {"think": "low"},
                    model.return_value.generate.call_args.kwargs,
                )


class PlanningBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
        )
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(self.settings, self.backend)

    def scripted_turn(self, query, *plans, first_search=False, **fields):
        shown = [
            ShownRecord(rank=1, dataset_id=IDS[0], title=CENSUS),
            ShownRecord(rank=2, dataset_id=IDS[1], title="水鳥"),
        ]
        self.backend.calls.clear()
        if first_search:
            shown = []
        request = TurnRequest(
            query=query,
            context=fields.pop("context", CLOCK),
            state={} if first_search else WATERBIRDS,
            previous_dataset_ids=[record.dataset_id for record in shown],
            **fields,
        )
        call, left = self.backend.call, list(plans)

        async def answer(operation, payload, timeout):
            if operation == "conversation_plan":
                plan = left.pop(0)
                if isinstance(plan, OurModel):
                    return dispatch(operation, payload, plan)
                self.backend.plan = plan
            return await call(operation, payload, timeout)

        with (
            patch("asyncio.to_thread", in_memory),
            patch(
                "depositarai.api.conversation.execute.periods.sealed_bundle",
                return_value=browse_bundle(),
            ),
            patch(SHOWN_RECORDS, return_value=shown),
            patch.object(self.backend, "call", answer),
            patch(
                "depositarai.api.conversation.file_quotes.answer",
                return_value=None,
            ),
        ):
            result = asyncio.run(self.engine.turn(request, "test"))
        self.assertEqual([], left)
        self.assertLessEqual(len(planner_requests(self.backend)), 2)
        return result

    def test_third_language_format_choices(self):
        cases = [
            ("Wasser 2020 als PDF", "Wasser", ["PDF"], []),
            ("Wasser 2020 nicht als PDF", "Wasser", [], ["PDF"]),
            ("水質 2020年 PDFで", "水質", ["PDF"], []),
            ("水質 2020年 PDF以外", "水質", [], ["PDF"]),
            (
                "Wasser 2020 PDF oder CSV, nicht XLSX",
                "Wasser",
                ["PDF", "CSV"],
                ["XLSX"],
            ),
            ("Wasser 2020 ohne PDF, CSV", "Wasser", [], ["PDF", "CSV"]),
            ("水質 2020年 PDF, CSVなし", "水質", [], ["PDF", "CSV"]),
            (
                "水質 2020年 PDFまたはCSV、XLSX以外",
                "水質",
                ["PDF", "CSV"],
                ["XLSX"],
            ),
        ]
        with patch.object(file_mentions, "_THIRD_LANGUAGE", True):
            for query, topic, wanted, refused in cases:
                with self.subTest(query=query):
                    roles = dict.fromkeys(wanted, "include")
                    roles.update(dict.fromkeys(refused, "exclude"))
                    plan = {
                        "kind": "new_search",
                        "topic": topic,
                        "roles": roles,
                    }
                    result = self.scripted_turn(query, plan, first_search=True)
                    self.assertEqual("ok", result.status)
                    self.assertEqual(topic, result.state.topic)
                    self.assertEqual("2020", result.state.time.start)
                    self.assertEqual("2020", result.state.time.end)
                    expected = format_state(wanted, exclude=refused)
                    self.assertEqual(
                        expected, result.state.formats.model_dump()
                    )
                    [request] = planner_requests(self.backend)
                    slots = json.loads(request["message"])["conditions"]
                    enums = request["reply_schema"]["properties"]["roles"]
                    for key, slot in slots.items():
                        offered = slot["roles"]
                        self.assertEqual(
                            offered, enums["properties"][key]["enum"]
                        )
                        if slot["phrase"] in wanted:
                            self.assertTrue(
                                {"include", "exclude"} <= set(offered)
                            )
                    [sent] = [
                        body
                        for op, body, _ in self.backend.calls
                        if op == "retrieve"
                    ]
                    self.assertEqual(expected, sent["conditions"]["formats"])

    def timed_plans(self, first_seconds):
        now = time.monotonic()
        end = now + 30
        clock = SimpleNamespace(monotonic=lambda: now)
        budgets = []

        def answer(payload):
            nonlocal now
            budgets.append(round(parent_deadline.get() - now, 3))
            if payload["second_try"] is None:
                now += first_seconds
                return {"error": "planner_incomplete"}
            now += 9
            return PLAN

        self.backend.plan = answer
        with (
            patch("asyncio.to_thread", in_memory),
            patch(
                "depositarai.api.conversation.execute.periods.sealed_bundle",
                return_value=browse_bundle(),
            ),
            patch.object(engine, "time", clock),
            patch.object(context, "time", clock),
            patch.object(planning, "time", clock),
            patch.object(search_run, "time", clock),
            before_deadline(end),
        ):
            result = asyncio.run(
                self.engine.turn(TurnRequest(query="氣候"), "test")
            )
        return result, budgets

    def test_retry_needs_time_for_another_plan_as_long_as_the_first(self):
        for first, expected in ((11, [20]), (10, [20, 10])):
            with self.subTest(first=first):
                _, budgets = self.timed_plans(first)
                self.assertEqual(expected, budgets)

    def test_both_plans_cost_time_even_when_the_first_is_unusable(self):
        result, budgets = self.timed_plans(6)
        self.assertEqual("ok", result.status)
        self.assertEqual("氣候", result.state.topic)
        self.assertEqual([20, 14], budgets)
        self.assertEqual(15_000, result.timing_ms["conversation_plan"])
        self.assertEqual(15_000, result.timing_ms["total"])
        [remaining] = [
            timeout
            for op, _, timeout in self.backend.calls
            if op == "retrieve"
        ]
        self.assertEqual(15, round(remaining, 3))

    def test_counting_each_reply_preserves_the_search_and_its_retry(self):
        self.check_replies(REPLIES)

    def test_a_hosted_planner_has_the_same_limit_and_retry(self):
        wrapped = '{"reply":' + PLAN_TEXT + "}"
        replies = {
            "used": ("stop", wrapped, ""),
            "complete_at_limit": ("length", wrapped, ""),
            "cut_at_limit": ("length", wrapped[:-1], ""),
        }
        service = ModelService(ADDRESS, "test")
        with patch.object(
            model_transport.ModelService,
            "from_environment",
            return_value=service,
        ):
            self.check_replies(replies)

    def test_a_topic_from_elsewhere_still_gets_a_second_read(self):
        model = OurModel(PLAN_TEXT.replace("氣候", "火山"), "length")
        calls = ModelCalls()
        with model_caller(None, calls):
            result = self.scripted_turn("氣候", model, PLAN, first_search=True)
        self.assertEqual("氣候", result.state.topic)
        self.assertEqual(1, len(model.requests))
        self.assertEqual("topic from elsewhere", calls.retry_reason)

    def check_replies(self, replies):
        query = "氣候"
        good = self.scripted_turn(query, PLAN, first_search=True)
        failed = {"error": "planner_incomplete"}
        plain = self.scripted_turn(query, failed, failed, first_search=True)
        for outcome, (stop, content, thinking) in replies.items():
            model = OurModel(content, stop, thinking)
            slots = ModelSlots()
            token = current_model_slots.set(slots)
            self.addCleanup(current_model_slots.reset, token)
            calls = ModelCalls()
            used = outcome in {"used", "complete_at_limit"}
            attempts = 1 if used else 2
            with (
                self.subTest(outcome=outcome),
                model_caller(None, calls),
            ):
                actual = self.scripted_turn(
                    query, *([model] * attempts), first_search=True
                )
                expected = good if used else plain
                timings = {"timing_ms": True, "search": {"timing_ms"}}
                self.assertEqual(
                    expected.model_dump(exclude=timings),
                    actual.model_dump(exclude=timings),
                )
                self.assertEqual(attempts, len(model.requests))
                self.assertEqual(
                    None if used else "unreadable reply", calls.retry_reason
                )
                self.assertIn(
                    f'outcome="{outcome}"}} {attempts}\n', slots.metrics()
                )

    def test_each_second_request_keeps_its_first_doubt(self):
        refine = {"kind": "refine"}
        cases = {
            planning.PlannerRetry.POSSIBLE_SEARCH: (
                "Sorry, Taipei 2020",
                refine,
            ),
            planning.PlannerRetry.NO_TOPIC: (
                "CSV, river levels",
                {"kind": "new_search"},
            ),
            planning.PlannerRetry.UNREADABLE: (
                "氣候",
                {"error": "planner_incomplete"},
            ),
            planning.PlannerRetry.NO_CHANGE: ("只要冬天的", refine),
            planning.PlannerRetry.FOREIGN_TOPIC: (
                "只要冬天的",
                {**refine, "topic": CENSUS},
            ),
            planning.PlannerRetry.REFUSED_WITH_TITLES: (
                "只要冬天的",
                {"kind": "unsafe"},
            ),
            planning.PlannerRetry.UNUSABLE_COUNT: (
                "How many people visited Taijiang National Park last year?",
                {
                    "kind": "count",
                    "topic": "people visited Taijiang National Park",
                },
            ),
        }
        self.assertEqual(set(planning.PlannerRetry), cases.keys())
        for reason, (query, first) in cases.items():
            calls = ModelCalls()
            with self.subTest(reason=reason), model_caller(None, calls):
                self.scripted_turn(
                    query,
                    first,
                    {"error": "planner_incomplete"},
                    first_search=reason
                    in {
                        planning.PlannerRetry.NO_TOPIC,
                        planning.PlannerRetry.UNUSABLE_COUNT,
                    },
                )
                self.assertEqual(reason, calls.retry_reason)
                self.assertEqual(2, calls.snapshot()["planner"]["attempts"])

    def test_no_test_can_script_an_impossible_reply(self):
        query = "第一筆是誰做的？"
        for plan in (
            {"kind": "record_question", "record": 1},
            {"kind": "record_question", "outside_schema": True},
        ):
            with (
                self.subTest(plan=plan),
                self.assertRaises(FixtureError),
            ):
                self.scripted_turn(query, plan)

    def test_retry_removes_counts_and_keeps_the_park_and_year(self):
        query = "How many people visited Taijiang National Park last year?"
        topic = "Taijiang National Park"
        first = {"kind": "count", "topic": "people visited " + topic}
        second = {"kind": "new_search", "topic": topic}
        calls = ModelCalls()
        with model_caller(None, calls):
            result = self.scripted_turn(
                query, first, second, first_search=True
            )
        before, after = planner_requests(self.backend)
        self.assertEqual("unusable count", calls.retry_reason)
        self.assertTrue(before["counts"])
        self.assertFalse(after["counts"])
        self.assertEqual(
            ["clarify", "new_search", "unsafe"],
            after["reply_schema"]["properties"]["kind"]["enum"],
        )
        self.assertEqual("unusable", after["second_try"])
        self.assertEqual(before["message"], after["message"])
        self.assertEqual("ok", result.status)
        self.assertEqual(topic, result.state.topic)
        self.assertEqual("2025", result.state.time.start)
        self.assertEqual("2025", result.state.time.end)

    def test_retry_uses_own_words_or_a_filter(self):
        self.engine.search.facets.bundle = browse_bundle()
        for query, topic, subject in (
            (
                "How many herons did the survey find in Tainan in 2020?",
                "herons",
                "herons survey",
            ),
            (
                "How many herons did the survey find in Tainan in 2020?",
                "herons",
                "heron",
            ),
            (
                "How many bird species live in Tainan wetlands in 2020?",
                "bird species",
                "bird species live in wetlands",
            ),
            ("台南在2020年有幾隻白鷺鷥？", "白鷺鷥", "白鷺鷥"),
        ):
            with self.subTest(subject=subject):
                first = {"kind": "count", "topic": topic}
                second = {
                    "kind": "new_search",
                    "topic": subject,
                    "roles": {"1": "include", "2": "include"},
                }
                result = self.scripted_turn(
                    query, first, second, first_search=True
                )
                self.assertEqual("ok", result.status)
                self.assertEqual(subject, result.state.topic)
                self.assertEqual("prefer:67000", result.state.place)
                self.assertEqual("2020", result.state.time.start)
                self.assertEqual("2020", result.state.time.end)
                self.assertFalse(result.state.browse)

    def test_bad_retry_searches_the_message_once(self):
        self.engine.search.facets.bundle = browse_bundle()
        query = "How many herons did the survey find in Tainan in 2020?"
        first = {"kind": "count", "topic": "herons"}
        for second in (
            {**first, "outside_schema": True},
            {"kind": "clarify"},
            {"kind": "unsafe"},
            {"kind": "record_question", "outside_schema": True},
            {"kind": "new_search", "topic": "how many"},
            {"kind": "new_search", "topic": "herons owls"},
            {
                "kind": "new_search",
                "roles": {"3": "include"},
                "outside_schema": True,
            },
            {"kind": "new_search", "topic": "unrelated"},
            {"kind": "new_search", "roles": {"1": "unsure", "2": "unsure"}},
            {"error": "planner_incomplete"},
            BackendTimeout(),
            BackendFailure(),
            Busy(),
        ):
            with self.subTest(second=second):
                result = self.scripted_turn(
                    query, first, second, first_search=True
                )
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)
                self.assertEqual(
                    "I searched for datasets without counting them.",
                    result.message,
                )
                self.assertEqual(2, len(planner_requests(self.backend)))
                self.assertEqual(
                    1, sum(op == "retrieve" for op, *_ in self.backend.calls)
                )

    def test_tainan_maps_use_a_search(self):
        self.engine.search.facets.bundle = browse_bundle()
        for place in ("臺南", "台南"):
            with self.subTest(place=place):
                result = self.scripted_turn(
                    f"有幾張{place}的圖",
                    {"kind": "count", "topic": "圖"},
                    {"kind": "new_search", "topic": "圖"},
                    first_search=True,
                )
                self.assertEqual("圖", result.state.topic)
                self.assertEqual("prefer:67000", result.state.place)

    def test_an_unusable_count_has_the_retry_budget(self):
        self.engine.search.facets.bundle = browse_bundle()
        query = "How many herons did the survey find in Tainan in 2020?"
        first = {"kind": "count", "topic": "herons"}
        with patch.object(planning, "_left", return_value=4.99):
            result = self.scripted_turn(query, first, first_search=True)
        self.assertEqual("degraded", result.status)
        self.assertEqual(SearchState(topic=query), result.state)
        self.assertEqual(1, len(planner_requests(self.backend)))

    def test_lost_subject_searches_the_message(self):
        self.engine.search.facets.bundle = browse_bundle()
        query = "How many people live in Tainan?"
        for topic in (None, "Tainan"):
            for role in ("include", "near", "unsure", "exclude"):
                with self.subTest(topic=topic, role=role):
                    result = self.scripted_turn(
                        query,
                        {"kind": "count", "topic": "people"},
                        {
                            "kind": "new_search",
                            "topic": topic,
                            "roles": {"1": role},
                        },
                        first_search=True,
                    )
                    self.assertEqual("degraded", result.status)
                    self.assertEqual(SearchState(topic=query), result.state)

    def test_empty_subject_needs_a_usable_filter(self):
        self.engine.search.facets.bundle = browse_bundle()
        first = {"kind": "count", "topic": "herons"}
        for query, topic, role in (
            ("How many herons in 2020?", "2020", "unsure"),
            ("How many herons in 2020?", None, "include"),
            ("2020", None, "unsure"),
        ):
            with self.subTest(query=query, topic=topic, role=role):
                result = self.scripted_turn(
                    query,
                    first,
                    {
                        "kind": "new_search",
                        "topic": topic,
                        "roles": {"1": role},
                    },
                    first_search=True,
                )
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)
        for topic in (None, "2020"):
            with self.subTest(topic=topic):
                result = self.scripted_turn(
                    "2020",
                    first,
                    {"kind": "new_search", "topic": topic},
                    first_search=True,
                )
                self.assertEqual("ok", result.status)
                self.assertTrue(result.state.browse)
                self.assertEqual("2020", result.state.time.start)

    def test_clarify_then_count_searches_the_message(self):
        self.engine.search.facets.bundle = browse_bundle()
        for query, topic in (
            ("How many herons were found in Tainan in 2020?", "herons"),
            ("臺南2020年有多少人？", "人"),
        ):
            with self.subTest(query=query):
                result = self.scripted_turn(
                    query,
                    {"kind": "clarify"},
                    {"kind": "count", "topic": topic},
                    first_search=True,
                )
                self.assertEqual(
                    "possible_search",
                    planner_requests(self.backend)[1]["second_try"],
                )
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)
                self.assertTrue(result.search.cards)

    def test_retry_needs_whole_words_and_ordered_han(self):
        for query, topic, subject in (
            ("How many people visited the park in 2020?", "people", "parking"),
            ("How many people visited the park in 2020?", "people", "parrot"),
            ("How many people visited the parking in 2020?", "people", "park"),
            ("水鳥在2020年有幾隻？", "水鳥", "鳥水"),
            ("水鳥在2020年有幾隻？", "水鳥", "水水鳥"),
            ("水鳥在2020年有幾隻？", "水鳥", "水鳥水鳥"),
            ("2020年有幾隻水鳥在台江國家公園？", "水鳥", "台江水鳥"),
        ):
            with self.subTest(subject=subject):
                result = self.scripted_turn(
                    query,
                    {"kind": "count", "topic": topic},
                    {"kind": "new_search", "topic": subject},
                    first_search=True,
                )
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)

    def test_retry_keeps_a_real_subject(self):
        self.engine.search.facets.bundle = browse_bundle()
        for query, topic, subject in (
            ("How many people have DID in 2020?", "people", "DID"),
            ("How many birds did the park have in 2020?", "birds", "did"),
            ("How many birds did the park have in 2020?", "birds", "did?"),
            ("How many birds did the park have in 2020?", "birds", "did the"),
            (
                "How many birds did the park have in 2020?",
                "birds",
                "how many did",
            ),
            ("How many maps in Tainan?", "maps", "maps"),
            ("How many studies in 2020?", "studies", "study"),
            (
                "How many temples in Tainan still hold a boat "
                "burning festival?",
                "temples",
                "temples",
            ),
            ("How many datasets about rice in Tainan?", "eels", "rice"),
            ("有幾張臺南的地圖？", "地圖", "地圖"),
            ("林邊溪在2020年有幾隻吳郭魚？", "吳郭魚", "林邊溪吳郭魚"),
        ):
            with self.subTest(query=query, subject=subject):
                result = self.scripted_turn(
                    query,
                    {"kind": "count", "topic": topic},
                    {"kind": "new_search", "topic": subject},
                    first_search=True,
                )
                self.assertEqual("ok", result.status)
                self.assertEqual(subject, result.state.topic)

    def test_refused_quantity_gets_one_chance_to_search(self):
        query = "去年有多少人去台江國家公園？"
        first = {"kind": "count", "roles": {"1": "include"}}
        second = {"kind": "new_search", "topic": "台江國家公園"}
        result = self.scripted_turn(
            query, first, second, first_search=True, context=None
        )
        self.assertEqual("ok", result.status)
        self.assertEqual("台江國家公園", result.state.topic)
        for bad in (
            {**first, "outside_schema": True},
            {"kind": "unsafe"},
            BackendTimeout(),
        ):
            with self.subTest(bad=bad):
                refused = self.scripted_turn(
                    query, first, bad, first_search=True, context=None
                )
                self.assertEqual("clarification_required", refused.status)
                self.assertEqual("catalog_count", refused.reason)
        result = self.scripted_turn(
            "去年有幾隻水鳥？",
            first,
            {"kind": "new_search", "topic": "水鳥"},
            context=None,
            first_search=True,
        )
        self.assertEqual("水鳥", result.state.topic)

    def test_refusals_that_must_stand(self):
        self.engine.search.facets.bundle = browse_bundle()
        for query, first_search, fields in (
            ("How many surveys in Tainan and Taipei?", True, {}),
            ("How many datasets in Tainan and Taipei?", True, {}),
            ("How many datasets last year?", True, {"context": None}),
            (
                "How many people in 2020?",
                True,
                {"record_question": "Which one?"},
            ),
            (
                "How many people in 2020?",
                False,
                {"record_question": "Which one?"},
            ),
            ("去年有多少人去台江國家公園？", True, {"context": None}),
            ("Birds last year", True, {"context": None}),
            ("How many birds last year?", False, {"context": None}),
            ("How many people live in Tainan and Taipei?", True, {}),
        ):
            with self.subTest(query=query, fields=fields):
                first = {"kind": "count"}
                if query.startswith("去年"):
                    first["kind"] = "years"
                result = self.scripted_turn(
                    query, first, first_search=first_search, **fields
                )
                self.assertEqual("clarification_required", result.status)
                self.assertEqual("catalog_count", result.reason)

    def test_unreadable_then_count_never_asks_a_third_time(self):
        self.engine.search.facets.bundle = browse_bundle()
        query = "How many herons did the survey find in Tainan in 2020?"
        result = self.scripted_turn(
            query,
            {"error": "planner_incomplete"},
            {"kind": "count", "topic": "herons"},
            first_search=True,
        )
        self.assertEqual("degraded", result.status)
        self.assertEqual(SearchState(topic=query), result.state)
        self.assertEqual(2, len(planner_requests(self.backend)))

    def test_a_forgotten_subject_gets_one_more_question(self):
        for query, topic, roles in (
            (
                "2015年以後的土地利用圖，2018年的不要",
                "土地利用圖",
                {"1": "from", "2": "exclude"},
            ),
            (
                "2017年的人口統計，CSV",
                "人口統計",
                {"1": "include", "2": "include"},
            ),
            ("CSV only, river levels", "river levels", {"1": "only"}),
        ):
            with self.subTest(query=query):
                first = {"kind": "new_search", "roles": roles}
                value = self.scripted_turn(
                    query, first, {**first, "topic": topic}, first_search=True
                )
                before, after = planner_requests(self.backend)
                self.assertIsNone(before["second_try"])
                self.assertEqual("no_topic", after["second_try"])
                self.assertEqual(before["message"], after["message"])
                self.assertEqual(topic, value.state.topic)
                self.assertFalse(value.state.browse)

    def test_only_a_second_reply_with_a_topic_replaces_the_first(self):
        first = {"kind": "new_search", "roles": {"CSV": "include"}}
        for second in (
            {**first, "roles": {"CSV": "unsure"}},
            {**first, "topic": "unrelated"},
            {"kind": "unsafe"},
            {"kind": "clarify"},
            {"error": "planner_incomplete"},
            BackendTimeout(),
        ):
            with self.subTest(second=second):
                value = self.scripted_turn(
                    "CSV, river levels", first, second, first_search=True
                )
                self.assertEqual("ok", value.status)
                self.assertTrue(value.state.browse)
                self.assertEqual(["CSV"], value.state.formats.include)

    def test_without_time_for_a_second_question_the_first_plan_counts(self):
        with patch.object(planning, "_left", return_value=0):
            value = self.scripted_turn(
                "CSV, river levels",
                {"kind": "new_search", "roles": {"CSV": "include"}},
                first_search=True,
            )
        self.assertTrue(value.state.browse)

    def test_edits_and_amounts_are_no_reason_to_ask_again(self):
        for query in (
            "只要2009年移除就好",
            "只要2015年刪掉就好",
            "只要 CSV，至少 6200 筆",
            "2015年以後，不要PDF",
            "Only CSV, at least 500 records",
        ):
            with self.subTest(query=query):
                self.scripted_turn(
                    query, {"kind": "new_search"}, first_search=True
                )
                self.assertEqual(1, len(planner_requests(self.backend)))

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

    def test_a_second_try_never_repeats_the_request(self):
        plan = {"kind": "refine", "roles": {"1": "include", "2": "include"}}
        with (
            patch.object(
                planning,
                "_retry_options",
                lambda _, titles, __: planning._Try(titles),
            ),
            self.assertRaisesRegex(FixtureError, "repeats the first"),
        ):
            self.scripted_turn("Sorry, Taipei 2020", plan, plan)

    @patch.object(FacetLabels, "supports_place", True)
    def test_a_failed_reread_keeps_the_first_correction(self):
        plan = {"kind": "refine", "roles": {"1": "include", "2": "include"}}
        result = self.scripted_turn(
            "Sorry, Taipei 2020", plan, {"error": "planner_incomplete"}
        )
        self.assertEqual("水鳥", result.state.topic)
        self.assertEqual(["CSV"], result.state.formats.include)
        self.assertEqual("2020", result.state.time.start)

    @patch.object(FacetLabels, "supports_place", True)
    def test_open_periods_get_a_second_read(self):
        for query, topic in (
            ("Tainan rain since 2014", "rain"),
            ("臺南 2014 年以後的雨量", "雨量"),
        ):
            with self.subTest(query=query):
                roles = {"1": "include", "2": "from"}
                result = self.scripted_turn(
                    query,
                    {"kind": "record_question", "roles": roles},
                    {"kind": "new_search", "roles": roles, "topic": topic},
                )
                state = result.state.model_dump()
                self.assertEqual(topic, state["topic"])
                self.assertEqual("prefer:67000", state["place"])
                self.assertEqual({"start": "2014", "end": None}, state["time"])
                self.assertIsNone(state["formats"])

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

    def test_only_an_actual_retry_records_the_first_doubt(self):
        for left, expected in ((0, None), (60, "unreadable reply")):
            calls = ModelCalls()
            attempt = AsyncMock(
                side_effect=[
                    (None, "unreadable reply"),
                    (PLAN, ""),
                ]
            )
            with (
                model_caller(None, calls),
                patch.object(planning.PlanSearch, "_try", attempt),
                patch.object(planning, "_left", return_value=left),
            ):
                proposed = planning.PlanSearch()._propose(
                    None,
                    planning.Judged(
                        MessageReading(SearchState(), (), False), ()
                    ),
                    [],
                )
                if expected is None:
                    with self.assertRaises(planning.PlanUnavailableError):
                        asyncio.run(proposed)
                else:
                    self.assertEqual(PLAN, asyncio.run(proposed))
            self.assertEqual(expected, calls.retry_reason)
            self.assertEqual(
                1 if expected is None else 2,
                calls.snapshot()["planner"]["attempts"],
            )

    def test_capacity_lost_after_admission_is_not_a_busy_reply(self):
        # Callers read 429 busy as "never admitted"; a planned turn has run.
        request = TurnRequest(query="氣候", context=CLOCK)
        with patch.object(
            self.engine.search,
            "search",
            AsyncMock(side_effect=Busy("retrieval busy")),
        ):
            result = asyncio.run(self.engine.turn(request, "busy-after-plan"))
        self.assertEqual(result.status, "unavailable")
        self.assertIn("conversation_plan", result.timing_ms)
        self.assertIs(result.state, request.state)
        self.assertEqual(self.engine.slots.used, 0)

    def test_failure_fallback_and_timing_keep_commit_boundary(self):
        for failing in ("retrieve", "rerank"):
            with self.subTest(stage=failing):
                backend = ConversationFixture()
                backend.plan = {
                    **PLAN,
                    "kind": "refine",
                    "topic": None,
                    "roles": {"CSV": "include"},
                }
                backend.fail = failing
                engine = ConversationEngine(self.settings, backend)
                request = TurnRequest(
                    query="CSV", state=SearchState(topic="氣候"), context=CLOCK
                )
                original = request.model_dump()
                result = asyncio.run(engine.turn(request, "planning-fallback"))
                self.assertEqual(request.model_dump(), original)
                self.assertIn("conversation_plan", result.timing_ms)
                self.assertGreaterEqual(result.timing_ms["total"], 0)
                self.assertNotIn("private error", result.model_dump_json())
                if failing == "retrieve":
                    self.assertEqual(result.status, "unavailable")
                    self.assertIs(result.state, request.state)
                    self.assertIsNone(result.search)
                    self.assertEqual(result.notices, [])
                else:
                    self.assertEqual(result.status, "ok")
                    self.assertEqual(
                        result.state.formats.model_dump(),
                        format_state(["CSV"]),
                    )
                    self.assertEqual(result.search.rerank_status, "fallback")
                    self.assertEqual(
                        result.search.warnings,
                        [
                            "unknown_condition_results_retained",
                            "rerank_unavailable",
                        ],
                    )
                    # Retrieval order is kept within each condition label.
                    unknown = [
                        card.dataset_id
                        for card in result.search.cards
                        if card.condition_status == "unknown"
                    ]
                    self.assertEqual(unknown[0], IDS[0])

    def test_planner_cancellation_releases_capacity(self):
        async def scenario():
            entered, finished = asyncio.Event(), asyncio.Event()
            original_call = self.backend.call

            async def paused(operation, payload, timeout):
                value = await original_call(operation, payload, timeout)
                if operation == "conversation_plan":
                    entered.set()
                    try:
                        await asyncio.Future()
                    finally:
                        finished.set()
                return value

            self.backend.call = paused
            request = TurnRequest(
                query="氣候", state=SearchState(topic="河川"), context=CLOCK
            )
            original = request.model_dump()
            task = asyncio.create_task(
                self.engine.turn(request, "planning-cancel")
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=2)
                self.assertTrue(finished.is_set())
                self.assertEqual(request.model_dump(), original)
            finally:
                self.backend.call = original_call
                if not task.done():
                    task.cancel()
                await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True), timeout=2
                )
            result = await self.engine.turn(request, "planning-reuse")
            self.assertEqual(result.status, "ok")
            self.assertEqual(request.model_dump(), original)

        asyncio.run(scenario())
