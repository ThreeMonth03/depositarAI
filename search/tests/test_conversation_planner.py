"""Validate planner output and recover within the turn budget."""

import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from search.api.conversation import cues
from search.api.conversation.engine import (
    PLAIN_RESERVE_S,
    TURN_DEADLINE_S,
    ConversationEngine,
)
from search.api.conversation.propose import PLAN_TIMEOUT_S
from search.api.conversation.wire_types import (
    PlanRequest,
    SearchState,
    TurnRequest,
)
from search.api.conversation.worker import RETRY_NOTES, VALUE_NOTE
from search.api.conversation.worker import plan as worker_plan
from search.api.shared.admission import Busy
from search.api.shared.backend import BackendTimeout
from search.api.shared.config import Settings
from search.catalog.query import normalize_query
from search.planning.contract import checked_query
from tests.support.conversation_http import (
    CLOCK,
    DATA_QUESTIONS,
    RESEARCH_QUERY,
    ConversationHTTPCase,
    PlanSequence,
    research_output,
    slot_replies,
)
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    include,
)
from tests.support.dataset_fixtures import formats as format_state

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class ConversationHTTPTests(ConversationHTTPCase):
    def test_raw_adapter_rejects_toolbar_only_fields_and_unknown_formats(self):
        state = SearchState(topic="河口觀測").model_dump()
        for extras in (
            *self.catalog_model_extras(),
            {"discarded_catalog_fields": []},
            {"formats": include("EXE")},
            {"formats": {"include": "keep", "exclude": ["EXE"]}},
        ):
            with self.subTest(extras=extras):
                self.backend.calls.clear()
                self.backend.plan = {**PLAN, **extras}
                response = self.send(query="找氣候資料", state=state)
                self.assertEqual(200, response.status_code)
                value = response.json()
                self.assertEqual(
                    ("degraded", "plan_unavailable"),
                    (value["status"], value["reason"]),
                )
                self.assertIsNone(value["plan"])
                self.assertEqual(
                    SearchState(topic="找氣候資料").model_dump(),
                    value["state"],
                )
                self.assertEqual(
                    [
                        "scope",
                        "conversation_plan",
                        "conversation_plan",
                        "retrieve",
                    ],
                    [op for op, _, _ in self.backend.calls],
                )
                self.assertEqual({}, self.backend.calls[-1][1]["conditions"])

    def assert_compiled_unicode_search(self, topic, expected, localized):
        self.backend.calls.clear()
        self.backend.plan = {**PLAN, "topic": topic, "topic_zh": localized}
        response = self.send(query="Find river datasets")
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()
        self.assertEqual("ok", result["status"])
        self.assertEqual(expected, result["plan"]["topic"])
        self.assertEqual(expected, result["state"]["topic"])
        translation = "河" * 255 + "株式会社"
        self.assertEqual(translation, result["plan"]["topic_zh"])
        (retrieval,) = [
            payload
            for op, payload, _ in self.backend.calls
            if op == "retrieve"
        ]
        self.assertEqual(expected, retrieval["query"])
        self.assertEqual([translation], retrieval["alternates"])

    def test_compiled_plan_normalization_can_expand_at_the_length_limit(self):
        self.assert_compiled_unicode_search(
            "river", "river", "河" * 255 + "㍿"
        )

    def test_compiled_plan_checks_shrinking_text_at_its_raw_length_limit(self):
        prefix = "r" * 254
        topic = prefix + "e\u0301"
        localized = "河" * 255 + "㍿"
        state = SearchState(topic="河口觀測").model_dump()
        self.backend.plan = {
            **PLAN,
            "topic": " " + topic,
            "topic_zh": localized,
        }
        response = self.send(query="Find river datasets", state=state)
        self.assertEqual(200, response.status_code)
        self.assertEqual("degraded", response.json()["status"])
        self.assertEqual(
            SearchState(topic="Find river datasets").model_dump(),
            response.json()["state"],
        )
        self.assertEqual(
            ["scope", "conversation_plan", "conversation_plan", "retrieve"],
            [op for op, _, _ in self.backend.calls],
        )

        # The topic shrinks while its localized counterpart expands.
        self.assert_compiled_unicode_search(topic, prefix + "é", localized)

    def test_compiled_clarification_accepts_normalized_unicode_options(self):
        first = "Ａ" + "河" * 55 + "㍿㍿"
        second = "Ｂ次流域e\u0301"
        options = ["A" + "河" * 55 + "株式会社株式会社", "B次流域é"]
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": {"options": [first, second]},
        }
        state = SearchState(topic="河口觀測").model_dump()
        response = self.send(
            clarification=True, query=f"找{first}或{second}的資料", state=state
        )
        self.assertEqual(200, response.status_code, response.text)
        value = response.json()
        self.assertEqual("ok", value["status"])
        self.assertEqual(state, value["state"])
        self.assertIsNotNone(value["search"])
        self.assertEqual(
            options, [checked_query(first), checked_query(second)]
        )

    def test_specific_clue_fallback_applies_year_and_csv(self):
        query = "找 2021 年港口照度監測的 CSV 資料"
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": "identifying_detail",
        }
        with patch.object(cues, "searchable_clue", return_value=False):
            clarification = self.send(query=query).json()["message"]
        self.backend.calls.clear()
        value = self.send(query=query).json()
        self.assertEqual("ok", value["status"], value)
        self.assertNotIn(clarification, value["notices"])
        topic = "2021 年港口照度監測"
        self.assertEqual(topic, value["state"]["topic"])
        (retrieval,) = [
            p for op, p, _ in self.backend.calls if op == "retrieve"
        ]
        self.assertEqual(topic, retrieval["query"])
        self.assertEqual(
            {
                "formats": format_state(["CSV"]),
                "time": {"start": "2021-01-01", "end": "2021-12-31"},
            },
            retrieval["conditions"],
        )
        operations = [op for op, _, _ in self.backend.calls]
        self.assertEqual(1, operations.count("conversation_plan"))

    def test_condition_retry_respects_unsafe_reply_and_no_topic(self):
        clarified = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "unsupported_condition",
        }
        backend = PlanSequence(
            clarified,
            {**PLAN, "action": "reject", "topic": None, "reason": "unsafe"},
        )
        result = self.run_turn(backend, query="找鐘聲量測，只要室內測點")
        self.assertEqual(
            ("rejected", "unsafe"), (result.status, result.reason)
        )
        self.assertFalse(any(op == "retrieve" for op, _, _ in backend.calls))
        backend = PlanSequence(clarified)
        result = self.run_turn(backend, query="只要 CSV，至少 6200 筆")
        self.assertEqual("ok", result.status)
        self.assertTrue(result.state.browse)
        self.assertEqual(
            ["CSV"], result.search.applied_conditions.formats.include
        )
        self.assertIn("6200", "".join(result.notices))
        self.assertEqual(
            ["scope", "conversation_plan"], [op for op, _, _ in backend.calls]
        )

    def test_named_conditions_reach_search_after_bad_plans(self):
        for query, names, extension in (
            ("尋找地質圖，請附 PNG 圖檔", ["PNG"], None),
            ("有 PNG 的鳥類棲地圖嗎", ["PNG"], None),
            ("需要堤防圖的 TIF 原圖", ["TIFF"], None),
            ("哪裡有 TIFF 版本的海圖", ["TIFF"], None),
            ("搜尋 DOCX 的調查範本", ["DOCX"], None),
            ("潮位紀錄表有 DOCX 格式嗎", ["DOCX"], None),
            ("請找 Excel 記錄的風速", ["XLSX"], None),
            ("想查潮差的 Excel 檔案", ["XLSX"], None),
            ("尋找 Word 文件的防洪手冊", ["DOCX"], None),
            ("河川報告有 Word 檔嗎", ["DOCX"], None),
            ("尋找可疊圖的 Shapefile 水系邊界", ["SHP"], "shapefile"),
            ("請找濕地範圍 Shapefile", ["SHP"], "shp"),
        ):
            with self.subTest(query=query):
                self.backend.plan = (
                    {**PLAN, "extensions": include(extension)}
                    if extension
                    else {**PLAN, "formats": include("CSV")}
                )
                self.assert_condition_search(
                    query, formats=format_state(names)
                )

    def test_invalid_empty_refinement_uses_a_legacy_pending_topic(self):
        self.backend.plan = {**PLAN, "action": "refine", "topic": None}
        response = self.send(query="2025年", pending="找最近的氣候資料")
        self.assertEqual(response.status_code, 200)
        value = response.json()
        self.assertEqual("ok", value["status"])
        self.assertIn("氣候", value["state"]["topic"])
        self.assertEqual(
            {"start": "2025", "end": "2025"}, value["state"]["time"]
        )
        self.assertIn(
            "conversation_plan", [call[0] for call in self.backend.calls]
        )
        self.assertIn("retrieve", [call[0] for call in self.backend.calls])

    def test_failures_do_not_commit_plan(self):
        for stage, planned in (
            ("scope", False),
            ("retrieve", True),
            ("condition_states", True),
        ):
            self.backend.fail = stage
            self.backend.plan = {
                **PLAN,
                "time_op": "set",
                "time": {"start": "2025", "end": "2025"},
            }
            response = self.send(
                query="2025 年的氣候", state={"topic": "河川"}
            )
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["state"]["topic"], "河川")
            self.assertNotIn("private error", response.text)
            # A failure after the plan applied reports it, uncommitted.
            self.assertEqual(planned, response.json()["plan"] is not None)

    def test_worker_error_envelope_never_reaches_retrieval(self):
        # An unreadable plan is asked once more, then the original text is
        # searched plainly: no condition comes from either envelope.
        self.backend.plan = {"error": "planner_incomplete"}
        with self.assertLogs(
            "search.api.conversation.engine", level="WARNING"
        ) as logs:
            response = self.send(state={"topic": "河川"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("planner_incomplete", " ".join(logs.output))
        value = response.json()
        self.assertEqual(
            ("degraded", "plan_unavailable", {"topic": "找氣候資料"}),
            (
                value["status"],
                value["reason"],
                {"topic": value["state"]["topic"]},
            ),
        )
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            ["scope", "conversation_plan", "conversation_plan", "retrieve"],
        )
        retrieve = self.backend.calls[-1][1]
        self.assertEqual(
            ("找氣候資料", {}), (retrieve["query"], retrieve["conditions"])
        )

    def test_an_unreadable_plan_is_asked_again_with_its_error(self):
        # Reported: the planner sometimes ends without visible JSON.
        query = "find coral bleaching data near 綠島 since 2015, CSV only"
        backend = PlanSequence(
            {"error": "planner_incomplete"},
            {
                **PLAN,
                "topic": "coral bleaching 綠島",
                "time_op": "set",
                "time": {"start": "2015", "end": None},
                "formats": include("CSV"),
            },
        )
        with self.assertLogs("search.api.conversation.engine", "WARNING"):
            result = self.run_turn(backend, query=query)
        self.assertEqual("ok", result.status)
        self.assertEqual(
            ({"start": "2015", "end": None}, format_state(["CSV"])),
            (
                result.state.time.model_dump(),
                result.state.formats.model_dump(),
            ),
        )
        plans = [c for c in backend.calls if c[0] == "conversation_plan"]
        self.assertEqual(
            [None, "planner_incomplete"],
            [payload["retry_after"] for _, payload, _ in plans],
        )
        self.assertEqual(query, plans[1][1]["query"])
        self.assertIn("conversation_plan_retry", result.timing_ms)

    def test_a_twice_invalid_plan_searches_the_original_text_plainly(self):
        # Reported: "end":"keep" inside the interval, twice.
        query = "找不是台北的空氣品質資料，也不要 2020 年以前的"
        state = {"topic": "河川", "formats": format_state(["CSV"])}
        self.backend.plan = {"error": "planner_invalid_output"}
        with self.assertLogs("search.api.conversation.engine", "WARNING"):
            response = self.send(query=query, state=state)
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(
            ("degraded", "plan_unavailable"),
            (value["status"], value["reason"]),
        )
        self.assertEqual(SearchState(topic=query).model_dump(), value["state"])
        self.assertIsNotNone(value["search"])
        self.assertEqual(
            ["scope", "conversation_plan", "conversation_plan", "retrieve"],
            [op for op, _, _ in self.backend.calls],
        )
        self.assertEqual(
            normalize_query(query), self.backend.calls[-1][1]["query"]
        )
        self.assertEqual({}, self.backend.calls[-1][1]["conditions"])

    def test_retry_and_plain_search_fit_the_turn_deadline(self):
        backend = ConversationFixture()
        backend.plan = {"error": "planner_invalid_output"}
        with (
            patch("search.api.conversation.engine.TURN_DEADLINE_S", 40),
            self.assertLogs("search.api.conversation.engine", "WARNING"),
        ):
            result = self.run_turn(backend, query="氣候")
        self.assertEqual("degraded", result.status)
        timeouts = [
            t for op, _, t in backend.calls if op == "conversation_plan"
        ]
        self.assertEqual(PLAN_TIMEOUT_S, timeouts[0])
        self.assertLessEqual(timeouts[1], 40 - PLAIN_RESERVE_S)
        # A retry that runs out of its share leaves the first plan.
        backend = PlanSequence(
            {"error": "planner_incomplete"}, BackendTimeout("late")
        )
        with self.assertLogs("search.api.conversation.engine", "WARNING"):
            result = self.run_turn(backend, query="氣候")
        self.assertEqual(
            ("degraded", "plan_unavailable"), (result.status, result.reason)
        )
        # Without time to spare, the turn searches plainly at once.
        backend = ConversationFixture()
        backend.plan = {"error": "planner_incomplete"}
        with (
            patch(
                "search.api.conversation.engine.PLAIN_RESERVE_S",
                TURN_DEADLINE_S,
            ),
            self.assertLogs("search.api.conversation.engine", "WARNING"),
        ):
            result = self.run_turn(backend, query="氣候")
        self.assertEqual("degraded", result.status)
        self.assertEqual(
            ["scope", "conversation_plan", "retrieve"],
            [c[0] for c in backend.calls],
        )

    def test_plain_search_without_room_after_a_failed_plan_is_unavailable(
        self,
    ):
        # The turn already ran, so it must not answer busy.
        backend = ConversationFixture()
        backend.plan = {"error": "planner_invalid_output"}
        engine = ConversationEngine(self.settings, backend)
        engine.search.plain_slots.used = engine.search.plain_slots.capacity
        with self.assertLogs("search.api.conversation.engine", "WARNING"):
            result = asyncio.run(
                engine.turn(TurnRequest(query="氣候", context=CLOCK), "full")
            )
        self.assertEqual(("unavailable", None), (result.status, result.search))


class WorkerTests(unittest.TestCase):
    def setUp(self):
        transport = patch("search.api.conversation.worker.ModelTransport")
        transport.start()
        self.addCleanup(transport.stop)

    def test_conversation_planner_constrains_the_final_channel(self):
        with patch("search.api.conversation.worker.LocalPlanner") as model:
            model.return_value.generate.return_value = {
                "status": "ok",
                "visible_output": json.dumps(
                    {
                        "action": "clarify",
                        "topic": None,
                        "time": "keep",
                        "formats": "keep",
                        "reason": "ambiguous_time",
                    }
                ),
            }
            result = worker_plan(
                TurnRequest(query="找最近的資料", context=CLOCK).model_dump()
            )
            self.assertEqual(result["reason"], "ambiguous_time")
            self.assertEqual(
                model.return_value.generate.call_args.kwargs,
                {"think": "low", "constrain_final": True},
            )

    @slot_replies("exclude")
    def test_same_local_date_sends_identical_model_inputs(self):
        topic = "台灣東部海岸 珊瑚白化 海水溫度"
        with patch("search.api.conversation.worker.LocalPlanner") as model:
            generate = model.return_value.generate
            output = research_output(topic)
            reply = json.loads(output["visible_output"])
            reply.update(
                formats="keep",
                mention_roles={"1": {"role": "exclude"}},
            )
            generate.return_value = {
                **output,
                "visible_output": json.dumps(reply),
            }
            for stamp in (
                "2026-09-17T16:00:00Z",
                "2026-09-18T15:59:59Z",
                "2026-09-18T16:00:00Z",
            ):
                result = worker_plan(
                    {
                        "query": RESEARCH_QUERY,
                        "context": {**CLOCK, "reference_time": stamp},
                    }
                )
                self.assertEqual(topic, result["topic"])
            first, same_day, next_day = generate.call_args_list
        self.assertEqual(first, same_day)
        self.assertEqual(first.args[1:], next_day.args[1:])
        self.assertEqual(first.kwargs, next_day.kwargs)
        self.assertIn(
            'Verified local reference date: "2026-09-18"', first.args[0]
        )
        self.assertIn(
            'Verified local reference date: "2026-09-19"', next_day.args[0]
        )

    def test_incomplete_generation_is_distinct_from_a_schema_failure(self):
        for output, expected in (
            (
                {"status": "incomplete", "visible_output": ""},
                "planner_incomplete",
            ),
            (
                {"status": "ok", "visible_output": "not JSON"},
                "planner_invalid_output",
            ),
        ):
            with patch("search.api.conversation.worker.LocalPlanner") as model:
                model.return_value.generate.return_value = output
                self.assertEqual(
                    worker_plan(TurnRequest(query="氣候").model_dump()),
                    {"error": expected},
                )

    def test_a_retry_names_the_first_error_outside_the_turn(self):
        output = {
            "status": "ok",
            "visible_output": json.dumps(
                {
                    "action": "new_search",
                    "topic": "氣候",
                    "time": "keep",
                    "formats": "keep",
                    "reason": "none",
                }
            ),
        }
        for code, words in (
            ("planner_incomplete", "before any visible JSON"),
            ("planner_invalid_output", "never inside {start,end}"),
        ):
            with (
                self.subTest(code=code),
                patch("search.api.conversation.worker.LocalPlanner") as model,
            ):
                model.return_value.generate.return_value = output
                worker_plan(
                    PlanRequest(query="氣候", retry_after=code).model_dump()
                )
                prompt, message = model.return_value.generate.call_args.args[
                    :2
                ]
                self.assertTrue(prompt.endswith(RETRY_NOTES[code]))
                self.assertIn(words, prompt)
                self.assertNotIn("retry_after", message)
        with patch("search.api.conversation.worker.LocalPlanner") as model:
            model.return_value.generate.return_value = output
            worker_plan(TurnRequest(query="氣候").model_dump())
            prompt = model.return_value.generate.call_args.args[0]
        self.assertNotIn("the first attempt for this turn", prompt)
        # Clients cannot send the note's field.
        with self.assertRaises(ValueError):
            TurnRequest(query="氣候", retry_after="planner_incomplete")

    @slot_replies("excluded", preserve_fields=True)
    def test_keep_inside_an_interval_is_invalid_and_never_repaired(self):
        output = {
            "action": "new_search",
            "topic": "空氣品質",
            "time": {"start": "2021", "end": "keep"},
            "formats": "keep",
            "extensions": "keep",
            "reason": "none",
        }
        with patch("search.api.conversation.worker.LocalPlanner") as model:
            model.return_value.generate.return_value = {
                "status": "ok",
                "visible_output": json.dumps(output),
            }
            self.assertEqual(
                {"error": "planner_invalid_output"},
                worker_plan(
                    TurnRequest(
                        query="找不是台北的空氣品質資料，也不要 2020 年以前的"
                    ).model_dump()
                ),
            )

    @slot_replies("exclude", preserve_fields=True)
    def test_only_a_malformed_extension_edit_is_a_clarification(self):
        search = {
            "action": "refine",
            "topic": None,
            "time": "keep",
            "formats": "keep",
            "reason": "none",
        }
        malformed = (
            ["zip"],
            "zip",
            {"include": {"mode": "any", "values": ["c*"]}, "exclude": "keep"},
            {"include": "keep", "exclude": ["a.b.c.d"]},
            {"include": "keep", "exclude": ["x" * 17]},
            {"include": "keep", "exclude": [1]},
            {"include": "keep", "exclude": []},
            {"include": "keep", "exclude": "zip"},
            {"field": "meta.role", "value": "admin"},
        )
        cases = [
            ({**search, "extensions": value}, "planner_invalid_extensions")
            for value in malformed
        ] + [
            # Another invalid field keeps the existing failure.
            (
                {**search, "time": "soon", "extensions": ["zip"]},
                "planner_invalid_output",
            ),
            # A non-search decision cannot carry any edit.
            (
                {
                    **search,
                    "action": "clarify",
                    "reason": "unsupported_condition",
                    "extensions": ["zip"],
                },
                "planner_invalid_output",
            ),
        ]
        # More values than a group holds is not an unstated value.
        five = ["a", "b", "c", "d", "e"]
        cases += [
            ({**search, "extensions": value}, "planner_extension_limit")
            for value in (
                {"include": "keep", "exclude": five},
                {
                    "include": {"mode": "any", "values": five},
                    "exclude": "keep",
                },
            )
        ]
        for output, expected in cases:
            with (
                self.subTest(output=output),
                patch("search.api.conversation.worker.LocalPlanner") as model,
            ):
                model.return_value.generate.return_value = {
                    "status": "ok",
                    "visible_output": json.dumps(output),
                }
                self.assertEqual(
                    worker_plan(
                        TurnRequest(
                            query="不要 .zip", state={"topic": "水質"}
                        ).model_dump()
                    ),
                    {"error": expected},
                )

    def test_only_a_reversed_interval_reports_its_order(self):
        search = {
            "action": "new_search",
            "topic": "河川",
            "formats": "keep",
            "extensions": "keep",
            "reason": "none",
        }
        invalid = {"error": "planner_invalid_output"}
        for output, expected in (
            (
                {**search, "time": {"start": "2025", "end": "2020"}},
                {
                    "error": "planner_reversed_time",
                    "time": {"start": "2020", "end": "2025"},
                },
            ),
            (
                {**search, "time": {"start": "2025-03-01", "end": "2025-02"}},
                {
                    "error": "planner_reversed_time",
                    "time": {"start": "2025-02", "end": "2025-03-01"},
                },
            ),
            # Another invalid field keeps the existing failure.
            (
                {
                    **search,
                    "formats": "soon",
                    "time": {"start": "2025", "end": "2020"},
                },
                invalid,
            ),
            # An impossible date is not an order question.
            (
                {**search, "time": {"start": "2025-02-30", "end": "2020"}},
                invalid,
            ),
        ):
            with (
                self.subTest(output=output),
                patch("search.api.conversation.worker.LocalPlanner") as model,
            ):
                model.return_value.generate.return_value = {
                    "status": "ok",
                    "visible_output": json.dumps(output),
                }
                self.assertEqual(
                    worker_plan(TurnRequest(query="河川").model_dump()),
                    expected,
                )

    def test_only_a_value_question_adds_the_program_note(self):
        turn = {
            "query": DATA_QUESTIONS[2],
            "state": {"topic": "氣候"},
            "context": CLOCK,
        }
        for value_question in (True, False):
            with (
                self.subTest(value_question=value_question),
                patch("search.api.conversation.worker.LocalPlanner") as model,
            ):
                model.return_value.generate.return_value = {
                    "status": "incomplete"
                }
                worker_plan(
                    PlanRequest(
                        **turn, value_question=value_question
                    ).model_dump()
                )
                prompt, message = model.return_value.generate.call_args.args[
                    :2
                ]
                self.assertEqual(value_question, VALUE_NOTE in prompt)
                self.assertEqual(
                    json.dumps(
                        TurnRequest(**turn).model_dump(exclude={"context"}),
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            key: value
                            for key, value in json.loads(message).items()
                            if key != "mentions"
                        },
                        ensure_ascii=False,
                    ),
                )

    def test_worker_selects_schema_using_verified_state_not_pending(self):
        for topic in ("", "氣候"):
            with (
                self.subTest(topic=topic),
                patch("search.api.conversation.worker.LocalPlanner") as model,
            ):
                model.return_value.generate.return_value = {
                    "status": "incomplete"
                }
                worker_plan(
                    TurnRequest(
                        query="2025年",
                        pending="找最近的氣候資料",
                        state=SearchState(topic=topic),
                    ).model_dump()
                )
                schema = model.return_value.generate.call_args.args[2]
                actions = [
                    branch["properties"]["action"]["enum"][0]
                    for branch in schema["anyOf"]
                ]
                self.assertEqual("refine" in actions, bool(topic))


class PlanningBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
        )
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(self.settings, self.backend)

    def test_planning_responses_preserve_state_and_notice_sequence(self):
        from search.api.conversation import extract as module

        events = []
        parser, backend_call = module.calendar_text, self.backend.call

        def recognize(query):
            events.append(("calendar", query))
            return parser(query)

        async def recorded_call(operation, payload, timeout):
            events.append(("backend", operation))
            return await backend_call(operation, payload, timeout)

        self.backend.call = recorded_call
        self.backend.plan = {**PLAN, "action": "refine", "topic": None}
        request = TurnRequest(
            query="民國111年",
            state=SearchState(
                topic="氣候",
                time={"start": "2020", "end": "2020"},
                formats=format_state(["CSV"]),
            ),
            context=CLOCK,
        )
        original = request.model_dump()
        with patch.object(module, "calendar_text", side_effect=recognize):
            result = asyncio.run(self.engine.turn(request, "planning-order"))
        self.assertEqual(result.status, "ok")
        self.assertEqual(
            events[:3],
            [
                ("calendar", request.query),
                ("backend", "conversation_plan"),
                ("backend", "conversation_translate"),
            ],
        )
        self.assertEqual(sum(event[0] == "calendar" for event in events), 1)
        self.assertEqual(result.state.time.start, "2022")
        self.assertEqual(
            result.state.formats.model_dump(), format_state(["CSV"])
        )
        self.assertIn("民國111年已換算", result.notices[0])
        self.assertIn("2022年", self.backend.calls[0][1]["query"])
        self.assertEqual(request.model_dump(), original)
        self.assertIn("conversation_plan", result.timing_ms)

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
                    "action": "refine",
                    "topic": None,
                    "formats": include("CSV"),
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
