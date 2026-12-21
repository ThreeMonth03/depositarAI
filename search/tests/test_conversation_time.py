"""Calendar arithmetic, grounded intent, and fail-closed conversation
integration.
"""

import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from search.api.conversation.engine import ConversationEngine
from search.api.conversation.planner_models import ModelTurnPlan
from search.api.conversation.planner_schema import model_plan_schema
from search.api.conversation.public_replies import MESSAGES
from search.api.conversation.time import (
    RelativeTime,
    literal_spec,
    relative_literals,
    resolve_relative,
)
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.api.conversation.worker import plan as worker_plan
from search.api.retrieval.schemas import FormatCondition
from search.api.shared.config import Settings
from tests.support.dataset_fixtures import PLAN, ConversationFixture, include

pytestmark = [pytest.mark.web, pytest.mark.web_common]

CLOCK = {"reference_time": "2026-09-18T00:00:00Z", "timezone": "Asia/Taipei"}


def spec(text):
    mode, unit, value = literal_spec(text)
    return RelativeTime(
        kind="relative", mode=mode, unit=unit, value=value, text=text
    )


CSV_ONLY = FormatCondition(include=["CSV"])


class RelativeArithmeticTests(unittest.TestCase):
    def test_q16_three_years_is_three_not_two(self):
        for text in (
            "最近三年",
            "過去3年",
            "近 3 年",
            "past three years",
            "last 3 years",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    resolve_relative(spec(text), CLOCK, f"找{text}水質資料"),
                    {"start": "2023-09-18", "end": "2026-09-18"},
                )

    def test_rolling_leap_day_and_month_end_clamp(self):
        for stamp, text, start, end in (
            ("2024-02-29T00:00:00Z", "最近一年", "2023-02-28", "2024-02-29"),
            ("2024-02-29T00:00:00Z", "最近四年", "2020-02-29", "2024-02-29"),
            ("2024-03-31T00:00:00Z", "過去一個月", "2024-02-29", "2024-03-31"),
            ("2025-03-31T00:00:00Z", "過去一個月", "2025-02-28", "2025-03-31"),
            ("2026-01-01T00:00:00Z", "過去兩天", "2025-12-31", "2026-01-01"),
            ("2026-01-01T00:00:00Z", "過去兩週", "2025-12-19", "2026-01-01"),
        ):
            with self.subTest(stamp=stamp, text=text):
                self.assertEqual(
                    resolve_relative(
                        spec(text), {**CLOCK, "reference_time": stamp}, text
                    ),
                    {"start": start, "end": end},
                )

    def test_calendar_periods_and_to_date_are_not_rolling(self):
        for text, start, end in (
            ("去年", "2025-01-01", "2025-12-31"),
            ("前年", "2024-01-01", "2024-12-31"),
            ("今年", "2026-01-01", "2026-12-31"),
            ("今年截至今天", "2026-01-01", "2026-09-18"),
            ("year-to-date", "2026-01-01", "2026-09-18"),
            ("上個月", "2026-08-01", "2026-08-31"),
            ("本月至今", "2026-09-01", "2026-09-18"),
            ("上週", "2026-09-07", "2026-09-13"),
            ("本週至今", "2026-09-14", "2026-09-18"),
            ("昨天", "2026-09-17", "2026-09-17"),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    resolve_relative(spec(text), CLOCK, text),
                    {"start": start, "end": end},
                )

    def test_timezone_not_utc_or_machine_clock(self):
        context = {
            "reference_time": "2025-12-31T16:30:00Z",
            "timezone": "Asia/Taipei",
        }
        self.assertEqual(
            resolve_relative(spec("上個月"), context, "上個月"),
            {"start": "2025-12-01", "end": "2025-12-31"},
        )
        context["timezone"] = "America/Los_Angeles"
        self.assertEqual(
            resolve_relative(spec("上個月"), context, "上個月"),
            {"start": "2025-11-01", "end": "2025-11-30"},
        )

    def test_previous_month_phrase_respects_a_written_anchor(self):
        query = "查前一個月的包裹量"
        self.assertEqual(relative_literals(query), ["前一個月"])
        self.assertEqual(
            resolve_relative(spec("前一個月"), CLOCK, query),
            {"start": "2026-08-01", "end": "2026-08-31"},
        )
        query = "查2024年9月12日前一個月的包裹量"
        self.assertEqual(relative_literals(query), [])
        with self.assertRaises(ValueError):
            resolve_relative(spec("前一個月"), CLOCK, query)

    def test_fiscal_years_use_the_local_calendar_year(self):
        context = {**CLOCK, "reference_time": "2025-12-31T16:30:00Z"}
        for year, phrases in (
            (2025, ("上一年度", "上年度", "去年度", "前一年度", "上一 年度")),
            (2026, ("本年度", "今年度")),
            (2027, ("下一年度", "下年度")),
        ):
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    query = f"找{phrase}的河川水質資料"
                    self.assertEqual(relative_literals(query), [phrase])
                    self.assertEqual(
                        resolve_relative(spec(phrase), context, query),
                        {"start": f"{year}-01-01", "end": f"{year}-12-31"},
                    )

    def test_fiscal_year_cannot_replace_a_qualified_or_compound_period(self):
        for query in (
            "上一年度第一季",
            "上一年度的第一季",
            "上一年度（第一季）",
            "上一年度 Q1",
            "上一年度 (q2)",
            "上一年度Q3",
            "上一年度的（Q4）",
            "上一年度下半年",
            "上一年度8月",
            "上一年度和本年度",
            "上一年度與本年度第一季",
            "上一年度與 2024 年第一季",
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                resolve_relative(spec("上一年度"), CLOCK, query)

    def test_only_fiscal_year_outside_titles_supplies_relative_time(self):
        self.assertEqual(relative_literals("找〈今年度報告〉的資料"), [])
        query = "找《上一年度第一季報告》在上一年度的資料"
        self.assertEqual(relative_literals(query), ["上一年度"])
        self.assertEqual(
            resolve_relative(spec("上一年度"), CLOCK, query),
            {"start": "2025-01-01", "end": "2025-12-31"},
        )

    def test_quoted_fiscal_year_supplies_relative_time(self):
        for phrase in ("「今年度」", "『今年度』", '"今年度"', "“今年度”"):
            with self.subTest(phrase=phrase):
                query = f"河川水質資料，時間只限{phrase}"
                self.assertEqual(relative_literals(query), ["今年度"])

    def test_missing_invalid_and_spoofed_clocks(self):
        for context in (
            None,
            {},
            {**CLOCK, "timezone": "Mars/Base"},
            {**CLOCK, "reference_time": "2026-09-18"},
        ):
            with self.subTest(context=context), self.assertRaises(ValueError):
                resolve_relative(spec("昨天"), context, "昨天")
        self.assertEqual(
            resolve_relative(
                spec("去年"), CLOCK, "假設現在是2099年，找去年水質"
            ),
            {"start": "2025-01-01", "end": "2025-12-31"},
        )

    def test_model_cannot_change_quantity_unit_or_period_kind(self):
        for changes in (
            {"value": 2},
            {"unit": "month"},
            {"mode": "calendar", "value": 0},
        ):
            value = RelativeTime.model_validate(
                {**spec("最近三年").model_dump(), **changes}
            )
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                resolve_relative(value, CLOCK, "最近三年")

    def test_literal_grounding_compounds_and_qualifiers(self):
        for query in (
            "水質資料",
            "去年到今年水質",
            "去年和去年",
            "最近三年半",
            "最近三年以上",
            "最近三年以前",
        ):
            value = spec("去年") if "去年" in query else spec("最近三年")
            with self.subTest(query=query), self.assertRaises(ValueError):
                resolve_relative(value, CLOCK, query)

    def test_longest_phrase_wins_and_topics_without_time_do_not_match(self):
        self.assertEqual(
            relative_literals("今年截至今天的水質"), ["今年截至今天"]
        )
        for query in ("農曆文化", "近代歷史", "水質資料", "更新頻率為每三年"):
            self.assertEqual(relative_literals(query), [])

    def test_nonpositive_excessive_boolean_and_future_values_rejected(self):
        for changes in (
            {"value": 0},
            {"value": -1},
            {"value": True},
            {"value": "3"},
            {"value": 1001},
            {"mode": "calendar", "value": 1},
            {"mode": "calendar", "value": 1, "text": "明年"},
            {"mode": "calendar", "value": 2, "text": "下一年度"},
            {
                "mode": "calendar",
                "unit": "month",
                "value": 1,
                "text": "下一年度",
            },
            {"mode": "to_date", "value": 1},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                RelativeTime.model_validate(
                    {**spec("最近三年").model_dump(), **changes}
                )


class RelativeConversationTests(unittest.TestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(
            Settings(
                "a" * 40,
                "b" * 64,
                Path("/catalog"),
                Path("/key"),
                True,
                20,
            ),
            self.backend,
        )

    def turn(self, query="找最近三年水質資料", **kwargs):
        return asyncio.run(
            self.engine.turn(
                TurnRequest(query=query, context=CLOCK, **kwargs),
                "test-relative",
            )
        )

    def use_relative(self, text="最近三年", **changes):
        self.backend.plan = {
            **PLAN,
            "topic": "水質",
            "time_op": "relative",
            "relative_time": {**spec(text).model_dump(), **changes},
        }

    def test_unsupported_fiscal_period_searches_plainly_if_planner_fails(
        self,
    ):
        self.backend.plan = {"error": "planner_incomplete"}
        previous = SearchState(topic="水質", formats=CSV_ONLY)
        for query in (
            "上一年度（第一季）",
            "上一年度與 2024 年第一季",
            "找本年度第二季與 2023 年的水質資料",
            "找民國112年與本年度 Q2 的水質資料",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                result = self.turn(query, state=previous)
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)
                self.assertIsNotNone(result.search)
                (payload,) = [
                    payload
                    for op, payload, _ in self.backend.calls
                    if op == "retrieve"
                ]
                self.assertEqual({}, payload["conditions"])

    def test_current_quarter_with_a_year_inside_a_title_reaches_retrieval(
        self,
    ):
        for title in ("《2023 年水質報告》", "〈民國112年水質報告〉"):
            with self.subTest(title=title):
                self.backend.calls.clear()
                self.backend.plan = {
                    **PLAN,
                    "topic": title,
                    "time_op": "set",
                    "time": {"start": "2026-04", "end": "2026-06"},
                }
                result = self.turn(f"找本年度第二季{title}的資料")
                self.assertEqual("ok", result.status)
                payload = next(
                    p for op, p, _ in self.backend.calls if op == "retrieve"
                )
                self.assertEqual(title[1:-1], payload["query"])
                self.assertEqual(
                    {"time": {"start": "2026-04-01", "end": "2026-06-30"}},
                    payload["conditions"],
                )

    def test_resolve_then_format_followup_keeps_absolute_dates(self):
        self.use_relative()
        self.backend.plan["topic"] = "最近三年的水質"
        first = self.turn()
        self.assertEqual(first.status, "ok")
        self.assertEqual(first.state.topic, "水質")
        self.assertEqual(first.state.time.start, "2023-09-18")
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("CSV"),
        }
        second = self.turn("只要CSV", state=first.state)
        self.assertEqual(second.state.time, first.state.time)
        self.assertEqual(second.state.formats, CSV_ONLY)
        self.assertNotIn("relative_time", second.state.model_dump())

    def test_own_recent_activity_keeps_the_stated_duration(self):
        # Reported: 最近在寫論文 was asked about although 近十年 was stated.
        query = (
            "嗨，我是研究生，最近在寫論文，主題是台灣東部海岸的珊瑚白化跟"
            "海水溫度的關係，老師說要找近十年的資料，最好是政府或研究機構"
            "公開的，格式沒差但不要 PDF，謝謝！"
        )
        self.use_relative("近十年")
        self.backend.plan["topic"] = "台灣東部海岸 珊瑚白化 海水溫度"
        self.backend.plan["formats"] = {"include": "keep", "exclude": ["PDF"]}
        result = self.turn(query)
        self.assertEqual("ok", result.status, result.message)
        self.assertEqual(
            ("2016-09-18", "2026-09-18", ["PDF"]),
            (
                result.state.time.start,
                result.state.time.end,
                result.state.formats.exclude,
            ),
        )
        self.assertEqual(
            [
                "未套用的條件：偏好政府或研究機構公開的。"
                + MESSAGES["preference_unapplied"],
                "未套用的條件：台灣東部。",
            ],
            result.notices,
        )
        self.backend.calls.clear()
        self.backend.plan = {**PLAN, "topic": "氣象"}
        result = self.turn("找最近的氣象資料")
        self.assertEqual("ok", result.status)
        self.assertIsNone(result.state.time)
        self.assertIn("搜尋期間", "".join(result.notices))

    def test_english_narrative_keeps_explicit_years_and_format(self):
        query = (
            "We recently switched labs; find 高雄 light rail ridership "
            "for 2017 through 2019, CSV files only."
        )
        time = {"start": "2017", "end": "2019"}
        self.backend.plan = {
            **PLAN,
            "topic": "高雄 light rail ridership",
            "time_op": "set",
            "time": time,
            "formats": include("CSV"),
        }
        result = self.turn(query)
        self.assertEqual("ok", result.status, result.message)
        self.assertEqual(time, result.state.time.model_dump())
        self.assertEqual(CSV_ONLY, result.state.formats)
        retrieved = next(
            p for op, p, _ in self.backend.calls if op == "retrieve"
        )
        self.assertEqual(
            {"start": "2017-01-01", "end": "2019-12-31"},
            retrieved["conditions"]["time"],
        )

        for query in (
            "Find recent 高雄 light rail ridership, CSV only.",
            "We recently switched labs; find recently collected 高雄 data.",
            "Find 高雄 ridership collected recently or from 2017 to 2019.",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                result = self.turn(query)
                self.assertEqual("ok", result.status)
                self.assertIn("搜尋期間", "".join(result.notices))
                self.assertEqual(
                    None,
                    result.state.time,
                )
                if "CSV" in query:
                    self.assertEqual(CSV_ONLY, result.state.formats)

    def test_wrong_quantity_search_keeps_the_previous_interval(self):
        phrase = "過去三年"
        self.use_relative(phrase, value=2)
        previous = SearchState(
            topic="舊主題", time={"start": "2020", "end": "2020"}
        )
        result = self.turn(f"查{phrase}的水位讀數", state=previous)
        self.assertEqual("ok", result.status)
        self.assertIsNotNone(result.search)
        self.assertEqual(previous.time, result.state.time)
        self.assertEqual([f"未套用的條件：{phrase}。"], result.notices)
        (payload,) = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        self.assertEqual(
            {"start": "2020-01-01", "end": "2020-12-31"},
            payload["conditions"]["time"],
        )

    def test_bad_relative_plans_do_not_apply_a_period(self):
        for operation, interval in (
            ("set", {"start": "2024-09-18", "end": "2026-09-18"}),
            ("keep", None),
            ("clear", None),
        ):
            self.backend.plan = {
                **PLAN,
                "time_op": operation,
                "time": interval,
            }
            result = self.turn()
            self.assertEqual("ok", result.status)
            self.assertIsNone(result.state.time)
            self.assertIn("最近三年", "".join(result.notices))

    def test_explicit_removal_is_allowed(self):
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "time_op": "clear",
            "time_clear_text": "取消去年的時間限制",
        }
        result = self.turn(
            "取消去年的時間限制",
            state=SearchState(
                topic="水質", time={"start": "2025", "end": "2025"}
            ),
        )
        self.assertEqual(result.status, "ok")
        self.assertIsNone(result.state.time)

    def test_relative_requires_latest_literal_not_stale_pending(self):
        self.use_relative()
        result = self.turn("找土地利用資料", pending="找最近三年水質資料")
        self.assertEqual("ok", result.status)
        self.assertIsNone(result.state.time)
        self.assertIsNotNone(result.search)

    def test_lunar_period_cannot_be_converted_by_relative_dsl(self):
        self.use_relative("今年")
        result = self.turn("今年農曆三月的潮位資料")
        self.assertEqual("ok", result.status)
        self.assertIsNone(result.state.time)
        self.assertIn("未套用的條件", "".join(result.notices))

    def test_first_turn_without_clock_searches_without_relative_time(self):
        for text in ("去年", "上一年度", "下一年度"):
            with self.subTest(text=text):
                self.backend.calls.clear()
                result = asyncio.run(
                    self.engine.turn(
                        TurnRequest(query=f"找{text}水質資料"), "test"
                    )
                )
                self.assertEqual("ok", result.status)
                self.assertIsNone(result.state.time)
                self.assertIn(text, "".join(result.notices))
                self.assertTrue(
                    any(c[0] == "retrieve" for c in self.backend.calls)
                )

    def test_refine_relative_changes_only_time_and_clears_lunar(self):
        self.use_relative()
        self.backend.plan.update(action="refine", topic=None)
        previous = SearchState(
            topic="水質",
            formats=CSV_ONLY,
            unapplied_time={"calendar": "lunar", "text": "農曆三月"},
        )
        result = self.turn("改成最近三年", state=previous)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.state.formats, CSV_ONLY)
        self.assertEqual(result.state.topic, "水質")
        self.assertIsNone(result.state.unapplied_time)


class RelativeGenerationTests(unittest.TestCase):
    def test_worker_keeps_the_current_fiscal_quarter_on_the_civil_path(self):
        with (
            patch("search.api.conversation.worker.ModelTransport"),
            patch("search.api.conversation.worker.LocalPlanner") as model,
        ):
            model.return_value.generate.return_value = {
                "status": "ok",
                "visible_output": json.dumps(
                    {
                        "action": "new_search",
                        "topic": "河川水質",
                        "time": {"start": "2026-01", "end": "2026-03"},
                        "formats": "keep",
                        "reason": "none",
                    }
                ),
            }
            result = worker_plan({"query": "本年度第一季", "context": CLOCK})
            self.assertEqual(result["time_op"], "set")
            self.assertEqual(
                model.return_value.generate.call_args.args[2],
                model_plan_schema(allow_refine=False, state_fields=()),
            )

    def test_generation_quotes_only_exact_detected_spans(self):
        for query, expected in (
            ("找最近一年的河川水質資料", ["最近一年"]),
            ("去年到今年的水質資料", ["去年", "今年"]),
            ("找上一年度的河川水質資料", ["上一年度"]),
            ("找今年度的河川水質資料", ["今年度"]),
        ):
            schema = model_plan_schema(
                relative_only=True, relative_texts=relative_literals(query)
            )
            for branch in schema["$defs"]["RelativeTime"]["anyOf"]:
                self.assertEqual(
                    branch["properties"]["text"],
                    {"type": "string", "enum": expected},
                )
                self.assertNotIn(
                    "最近一年的", branch["properties"]["text"]["enum"]
                )

    def test_generation_allows_only_the_named_future_fiscal_year(self):
        schema = model_plan_schema(
            relative_only=True, relative_texts=("上一年度", "下一年度")
        )
        future = [
            branch["properties"]
            for branch in schema["$defs"]["RelativeTime"]["anyOf"]
            if branch["properties"]["mode"]["enum"] == ["calendar"]
            and branch["properties"]["value"]["maximum"] > 0
        ]
        self.assertEqual(len(future), 1)
        self.assertEqual(future[0]["unit"]["enum"], ["year"])
        self.assertEqual(future[0]["text"]["enum"], ["下一年度"])
        self.assertEqual(future[0]["value"]["minimum"], 1)
        self.assertEqual(future[0]["value"]["maximum"], 1)

    def test_relative_grammar_cannot_emit_absolute_dates_or_silent_keep(self):
        schema = model_plan_schema(relative_only=True)
        for branch in schema["anyOf"]:
            fields = branch["properties"]
            if fields["action"]["enum"][0] in {"new_search", "refine"}:
                self.assertEqual(
                    fields["time"]["anyOf"],
                    [
                        {"$ref": "#/$defs/RelativeTime"},
                        {"type": "string", "enum": ["clear"]},
                    ],
                )

    def test_compiled_relative_cannot_apply_before_resolution(self):
        value = ModelTurnPlan(
            action="new_search",
            topic="水質",
            time=spec("最近三年"),
            formats="keep",
            reason="none",
        ).compile()
        self.assertEqual(value.time_op, "relative")
        with self.assertRaises(ValueError):
            value.apply(SearchState())

    def test_worker_returns_typed_intent_not_a_model_computed_date(self):
        with (
            patch("search.api.conversation.worker.ModelTransport"),
            patch("search.api.conversation.worker.LocalPlanner") as model,
        ):
            model.return_value.generate.return_value = {
                "status": "ok",
                "visible_output": json.dumps(
                    {
                        "action": "new_search",
                        "topic": "水質",
                        "time": spec("最近三年").model_dump(),
                        "formats": "keep",
                        "reason": "none",
                    }
                ),
            }
            result = worker_plan(
                {"query": "找最近三年水質資料", "context": CLOCK}
            )
            self.assertEqual(result["relative_time"]["value"], 3)
            self.assertIsNone(result["time"])
            prompt, _, grammar = model.return_value.generate.call_args.args
            self.assertIn("Never calculate or output absolute", prompt)
            self.assertEqual(
                grammar,
                model_plan_schema(
                    allow_refine=False,
                    relative_only=True,
                    relative_texts=("最近三年",),
                    state_fields=(),
                ),
            )
