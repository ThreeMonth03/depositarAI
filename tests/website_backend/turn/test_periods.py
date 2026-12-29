"""Check how a time expression changes the period sent to retrieval."""

from collections.abc import Mapping
from typing import Any

from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalResponse
from tests.support.dataset_fixtures import PLAN, ConversationFixture, formats

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_mixed_years_and_formats_get_a_notice_without_choices(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            "kind": "new_search",
            "topic": "水質",
            "roles": {
                "2023 年": "include",
                "PDF": "include",
                "2024 年": "include",
                "CSV": "include",
            },
        }
        response = self.turn(
            query="同時查 2023 年的水質 PDF 和 2024 年的水質 CSV"
        )
        self.assertEqual(200, response.status_code, response.text)
        value = response.json()
        self.assertNotIn("choices", value["condition_editor"])
        self.assertIsNone(value["result"]["state"]["time"])
        self.assertEqual(
            formats(["PDF", "CSV"]), value["result"]["state"]["formats"]
        )
        self.assertEqual(
            ["未套用的條件：2023 年、2024 年。"],
            [notice["text"] for notice in value["result"]["notices"]],
        )
        self.assertEqual(
            value["result"]["notices"][0]["code"], "conditions_omitted"
        )
        self.assert_edit_error(
            {"op": "choose", "id": "a" * 64}, "invalid_condition_edit"
        )

    def test_excess_format_mentions_are_omitted_and_not_stored(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "JSON")
        backend.calls.clear()
        backend.plan = {"kind": "refine", "topic": "河川"}
        reply = self.reference_turn("列出河川資料。" + "PDF。" * 33, 1)
        self.assertEqual(original, reply.state)
        self.assertIn("PDF", "".join(reply.notices))
        backend.plan = {**PLAN, "topic": "河川水質", "roles": {"PDF": "also"}}
        reply = self.reference_turn("找河川水質 PDF 資料", 2)
        self.assertEqual(["PDF"], reply.state.formats.include)

    def test_a_reference_to_an_earlier_choice_changes_no_condition(self):
        backend = self.use_conversation_engine()
        state = self.start_reference_session(backend, "JSON")
        for version, query in enumerate(
            ("改回上一版吧！", "第一個就好", "剛剛那個選項"), 1
        ):
            with self.subTest(query=query):
                backend.plan = {"kind": "clarify", "topic": query}
                reply = self.reference_turn(
                    query, version, "clarification_required"
                )
                self.assertEqual(state, reply.state)
                self.assertEqual(state, self.store.get(self.token).state)

    def test_dated_format_alternatives_search_both_subjects(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            "kind": "new_search",
            "topic": "水質 空氣品質",
            "roles": {
                "2020 年": "include",
                "CSV": "include",
                "2023 年": "include",
                "PDF": "include",
            },
        }
        reply = self.reference_turn(
            "找 2020 年的水質資料，格式限 CSV；"
            "或者找 2023 年的空氣品質資料，格式限 PDF",
            0,
        )
        self.assertEqual(SearchState(topic="水質 空氣品質"), reply.state)
        self.assertEqual(
            ["未套用的條件：2020 年、CSV、2023 年、PDF。"], reply.notices
        )

    def test_time_repair_or_omission_applies_the_stated_format_in_one_turn(
        self,
    ):
        backend = self.use_conversation_engine()
        for wording, year, last_year, notice in (
            ("2025 年到 2020 年", "2020", "2025", "已改為"),
            ("108 年", "2019", "2019", "換算為西元"),
            ("最近", None, None, "未套用的條件：最近。"),
        ):
            with self.subTest(wording=wording):
                self.start_reference_session(backend, "PDF")
                backend.calls.clear()
                backend.plan = {
                    **PLAN,
                    "topic": "河川水質",
                    "roles": {wording: "include", "CSV": "also"},
                }
                reply = self.reference_turn(
                    f"找 {wording}的河川水質，只要 CSV", 1
                )
                self.assertEqual(["CSV"], reply.state.formats.include)
                self.assertIn(notice, "".join(reply.notices))
                applied = reply.search.applied_conditions
                self.assertEqual(["CSV"], applied.formats.include)
                if year:
                    self.assertEqual(f"{year}-01-01", applied.time.start)
                    self.assertEqual(f"{last_year}-12-31", applied.time.end)
                else:
                    self.assertIsNone(applied.time)

    def test_half_year_follows_dates_and_formats_that_cannot_be_paired(self):
        backend = self.use_conversation_engine()
        state = self.start_reference_session(backend, "CSV")
        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {
                "2020年": "include",
                "CSV": "only",
                "2023年": "include",
                "PDF": "only",
            },
        }
        reply = self.reference_turn("2020年的CSV或2023年的PDF", 1)
        self.assertEqual(state, reply.state)
        self.assertEqual(
            ["未套用的條件：2020年、CSV、2023年、PDF。"], reply.notices
        )
        self.assert_half_year_answer(backend, 2, state)

    def assert_half_year_answer(
        self, backend: ConversationFixture, version: int, state: SearchState
    ):
        backend.calls.clear()
        backend.plan["roles"] = {"2024年上半年": "include"}
        reply = self.reference_turn("2024年上半年", version)
        self.assertEqual(
            {
                **state.model_dump(),
                "time": {"start": "2024-01", "end": "2024-06"},
            },
            reply.state.model_dump(),
        )
        self.assertEqual(reply.state, self.store.get(self.token).state)
        self.assertEqual(
            [
                {
                    "time": {"start": "2024-01-01", "end": "2024-06-30"},
                    "formats": state.formats.model_dump(),
                }
            ],
            [
                p["conditions"]
                for op, p, _ in backend.calls
                if op == "retrieve"
            ],
        )

    def test_half_year_keeps_the_new_topic_and_its_conditions(self):
        backend = self.use_conversation_engine()
        self.start_reference_session(backend, "CSV")
        backend.plan = {
            **PLAN,
            "topic": "空氣品質",
            "roles": {"112年": "include", "JSON": "also"},
        }
        chosen = self.reference_turn(
            "找112年的空氣品質資料，只要JSON", 1
        ).state
        self.assertEqual("空氣品質", chosen.topic)
        self.assertEqual(["JSON"], chosen.formats.include)
        self.assertEqual("2023", chosen.time.start)
        self.assert_half_year_answer(backend, 2, chosen)

    def test_disjoint_period_addition_does_not_drop_a_readable_format_edit(
        self,
    ):
        backend = self.use_conversation_engine()
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {
                "2010 到 2015 年": "include",
                "PDF": "include",
                "ZIP": "exclude",
            },
        }
        committed = self.reference_turn(
            "找 2010 到 2015 年的河川水質，只要 PDF，不要 ZIP", 0
        ).state
        backend.plan = {
            "kind": "refine",
            "roles": {"2017 年": "unsure", "CSV": "only"},
        }
        first = self.reference_turn("再加上 2017 年，格式改成 CSV", 1)
        self.assertEqual(committed.time, first.state.time)
        self.assertEqual(["CSV"], first.state.formats.include)
        self.assertEqual(["ZIP"], first.state.formats.exclude)
        self.assertIn("2017", "".join(first.notices))
        backend.plan = {
            "kind": "refine",
            "roles": {"2010 年到 2017 年": "include", "CSV": "only"},
        }
        reply = self.reference_turn("改為 2010 年到 2017 年，格式限 CSV", 2)
        self.assertEqual("2017", reply.state.time.end)
        self.assertEqual(["CSV"], reply.state.formats.include)

    def assert_retrieval_dates(
        self, backend: ConversationFixture, start: str, end: str
    ):
        sent = [
            payload["conditions"]["time"]
            for op, payload, _ in backend.calls
            if op == "retrieve"
        ]
        self.assertEqual([{"start": start, "end": end}], sent)

    def test_previous_fiscal_year_searches_the_complete_calendar_year(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {"上一年度": "include"},
        }
        reply = self.reference_turn("找上一年度的河川水質資料", 0)

        self.assertEqual(reply.reason, "none")
        self.assertIsNotNone(reply.search)
        self.assertEqual(
            reply.state.time.model_dump(), {"start": "2025", "end": "2025"}
        )
        self.assertEqual(self.store.get(self.token).state, reply.state)
        self.assert_retrieval_dates(backend, "2025-01-01", "2025-12-31")

    def test_quoted_fiscal_year_reaches_retrieval(self):
        backend = self.use_conversation_engine()
        self.start_reference_session(backend, "CSV")
        backend.calls.clear()
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {"1": "include"},
        }
        reply = self.reference_turn("河川水質資料，時間只限「今年度」", 1)

        self.assertIsNotNone(reply.search)
        self.assertEqual(
            reply.state.time.model_dump(), {"start": "2026", "end": "2026"}
        )
        self.assertEqual(self.store.get(self.token).state, reply.state)
        self.assert_retrieval_dates(backend, "2026-01-01", "2026-12-31")

    def test_followups_after_a_dropped_disjoint_period(self):
        backend = self.use_conversation_engine()
        period = {"start": "2010", "end": "2015"}
        topic = "森林調查"
        csv_json = formats(["CSV", "JSON"], mode="all")
        cases = (
            ("找森林調查資料", {}, None, None),
            (
                "只要 2010 到 2015 年",
                {"2010 到 2015 年": "include"},
                period,
                None,
            ),
            ("也要 2020 年", {"2020 年": "unsure"}, period, None),
            (
                "改成 CSV 和 JSON 都要",
                {"CSV": "include", "JSON": "include"},
                period,
                csv_json,
            ),
            ("取消時間限制", {"取消時間限制": "remove"}, None, csv_json),
        )
        for version, (query, roles, interval, files) in enumerate(cases):
            with self.subTest(query=query):
                backend.plan = {
                    "kind": "refine" if version else "new_search",
                    "topic": None if version else topic,
                    "roles": roles,
                }
                backend.calls.clear()
                reply = self.reference_turn(query, version)
                expected = SearchState(
                    topic=topic, time=interval, formats=files
                )
                self.assertEqual(expected, reply.state)
                session = self.store.get(self.token)
                self.assertEqual(expected, session.state)
                sent = [
                    payload["conditions"]
                    for operation, payload, _ in backend.calls
                    if operation == "retrieve"
                ]
                if version == 2:
                    self.assertIn("2020", "".join(reply.notices))
                days = {"start": "2010-01-01", "end": "2015-12-31"}
                conditions = {"time": interval and days, "formats": files}
                conditions = {k: v for k, v in conditions.items() if v}
                self.assertEqual([conditions], sent)
                self.assert_applied_conditions(conditions, reply.search)

    def assert_applied_conditions(
        self, expected: Mapping[str, Any], search: RetrievalResponse
    ):
        applied = search.applied_conditions
        files = applied and applied.formats
        self.assertEqual(expected.get("formats"), files and files.model_dump())
        time = applied and applied.time
        self.assertEqual(
            expected.get("time"),
            time and {"start": time.start, "end": time.end},
        )

    def test_dropped_period_keeps_explicit_format_replacements(self):
        backend = self.use_conversation_engine()
        for edit, mode, values in (
            ("格式改成 CSV 或 JSON", "any", ["CSV", "JSON"]),
            ("改成 CSV", "any", ["CSV"]),
            ("改成 CSV 和 JSON 都要", "all", ["CSV", "JSON"]),
        ):
            with self.subTest(edit=edit):
                previous = self.start_reference_session(backend, "PDF")
                backend.plan = {
                    "kind": "refine",
                    "roles": {"2015 年": "unsure"},
                }
                omitted = self.reference_turn("也要 2015 年", 1)
                self.assertEqual(previous.time, omitted.state.time)
                self.assertIn("2015", "".join(omitted.notices))
                backend.calls.clear()
                backend.plan = {
                    "kind": "refine",
                    "roles": dict.fromkeys(
                        set(values) & {"CSV", "JSON"}, "only"
                    ),
                }
                reply = self.reference_turn(edit, 2)
                files = formats(values, mode=mode, exclude=["ZIP"])
                self.assertEqual(previous.time, reply.state.time)
                self.assertEqual(files, reply.state.formats.model_dump())
                self.assertEqual(
                    [
                        {
                            "time": {
                                "start": "2021-01-01",
                                "end": "2021-12-31",
                            },
                            "formats": files,
                        }
                    ],
                    [
                        p["conditions"]
                        for op, p, _ in backend.calls
                        if op == "retrieve"
                    ],
                )
                session = self.store.get(self.token)
                self.assertEqual(reply.state, session.state)

    def test_time_queries_use_expected_retrieval_dates(self):
        cases = (
            (
                "river quality between 2022-01-01 and 2023-12-31",
                {"1": "include"},
                "river quality",
                "2022-01-01",
                "2023-12-31",
            ),
            (
                "第一季",
                {"第一季": "include"},
                None,
                "2021-01-01",
                "2021-03-31",
            ),
            (
                "找 2024 年「本年度績效」計畫的資料",
                {"2024 年": "include", "本年度": "topic"},
                "計畫",
                "2024-01-01",
                "2024-12-31",
            ),
            # Neither disjoint year replaces the 2021 filter in force.
            (
                "2019、2021 年",
                {"2019": "include", "2021 年": "include"},
                None,
                "2021-01-01",
                "2021-12-31",
            ),
        )
        backend = self.use_conversation_engine()
        for query, roles, topic, start, end in cases:
            with self.subTest(query=query):
                previous = self.start_reference_session(backend, "CSV")
                backend.calls.clear()
                backend.plan = {
                    "kind": "new_search" if topic else "refine",
                    "topic": topic,
                    "roles": roles,
                }
                reply = self.reference_turn(query, 1)
                self.assertEqual("none", reply.reason)
                self.assertIsNotNone(reply.search)
                self.assertEqual(self.store.get(self.token).state, reply.state)
                self.assert_retrieval_dates(backend, start, end)
                if query == "2019、2021 年":
                    self.assertEqual(previous, reply.state)
                    self.assertTrue(reply.notices)

    def test_a_range_in_two_phrases_searches_both_ends(self):
        backend = self.use_conversation_engine()
        start, end = "2022 年 1 月 1 日", "2023 年 12 月 31 日"
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {start: "include", end: "include"},
        }
        reply = self.reference_turn(
            f"找 {start}起，至 {end}止的河川水質資料", 0
        )
        self.assertEqual(
            {"start": "2022-01-01", "end": "2023-12-31"},
            reply.state.time.model_dump(),
        )
