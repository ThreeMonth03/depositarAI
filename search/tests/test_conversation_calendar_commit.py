"""Commit calendar and quantity conditions to search state."""

import unittest
from unittest.mock import patch

import pytest

from search.api.conversation.wire_types import SearchState
from search.planning.conditions import validate_conditions
from tests.support.dataset_fixtures import (
    PLAN,
    ConversationHTTPFixture,
    browse_bundle,
    include,
)
from tests.support.dataset_fixtures import formats as format_state

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class CalendarCommitTests(unittest.TestCase):
    def setUp(self):
        self.http = ConversationHTTPFixture(self)
        self.previous = SearchState(
            topic="砂洲分布", time={"start": "1880", "end": "2025"}
        ).model_dump()

    def turn(self, query, **plan):
        self.http.backend.calls.clear()
        self.http.backend.plan = {**PLAN, "topic": "砂洲分布", **plan}
        response = self.http.turn(query=query, state=self.previous)
        self.assertEqual(200, response.status_code, response.text)
        retrieval = [
            payload["conditions"].get("time")
            for op, payload, _ in self.http.backend.calls
            if op == "retrieve"
        ]
        return response.json(), retrieval

    def assert_calendar_search_keeps_time(self, value, retrieval, *dates):
        self.assertEqual("ok", value["status"], value)
        self.assertEqual(self.previous["time"], value["state"]["time"])
        self.assertIsNotNone(value["search"])
        original = self.previous["time"]
        expected = validate_conditions({"time": original}) if original else {}
        actual = (
            validate_conditions({"time": retrieval[0]}) if retrieval[0] else {}
        )
        self.assertEqual(expected, actual)
        if dates:
            self.assertTrue(value["notices"])

    def test_month_and_season_edits_apply_inside_the_committed_year(self):
        self.previous["time"] = {"start": "2024-02", "end": "2024-10"}
        self.previous["formats"] = format_state(["CSV"])
        for query, start, end in (
            ("改查 2 月到 4 月的資料", "2024-02-01", "2024-04-30"),
            ("換成春季至秋季", "2024-03-01", "2024-11-30"),
            ("改成第二季到第三季", "2024-04-01", "2024-09-30"),
            ("Change it to March through June.", "2024-03-01", "2024-06-30"),
            ("改查 2020 年 2 月到 4 月", "2020-02-01", "2020-04-30"),
            ("改成 2020 年春季到夏季", "2020-03-01", "2020-08-31"),
        ):
            with self.subTest(query=query):
                value, retrieval = self.turn(
                    query,
                    action="clarify",
                    topic=None,
                    reason="ambiguous_time",
                    clarification="month",
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual([{"start": start, "end": end}], retrieval)
                self.assertEqual(
                    self.previous["topic"], value["state"]["topic"]
                )
                self.assertEqual(
                    self.previous["formats"],
                    value["search"]["applied_conditions"]["formats"],
                )

    def test_month_clause_and_format_edit_apply_together(self):
        self.previous["time"] = {"start": "2025", "end": "2025"}
        self.previous["formats"] = format_state(["CSV"])
        value, retrieval = self.turn(
            "期間限定五月到九月，另外換成 PDF",
            action="refine",
            topic=None,
            time_op="set",
            time={"start": "2025-06", "end": "2025-09"},
            formats=include("PDF"),
        )
        self.assertEqual("ok", value["status"], value)
        self.assertEqual(
            [{"start": "2025-05-01", "end": "2025-09-30"}], retrieval
        )
        self.assertEqual(
            format_state(["PDF"]),
            value["search"]["applied_conditions"]["formats"],
        )
        self.assertEqual(self.previous["topic"], value["state"]["topic"])

    def test_month_edit_keeps_the_year_and_other_conditions(self):
        self.previous["time"] = {"start": "2023", "end": "2023"}
        self.previous["formats"] = format_state(["PDF"])
        for query in (
            "年份不用改，期間限定四月到七月",
            "改成同年四月到七月，PDF 別改",
            "改看四月到七月，格式不動",
        ):
            with self.subTest(query=query):
                value, retrieval = self.turn(
                    query,
                    action="refine",
                    topic=None,
                    time_op="set",
                    time={"start": "2023-04", "end": "2023-07"},
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(
                    [{"start": "2023-04-01", "end": "2023-07-31"}], retrieval
                )
                self.assertEqual(
                    self.previous["formats"], value["state"]["formats"]
                )

    def test_mixed_month_edit_without_a_year_still_asks(self):
        value = self.turn(
            "期間限定五月到九月，另外換成 PDF",
            action="refine",
            topic=None,
            time_op="set",
            time={"start": "2025-05", "end": "2025-09"},
            formats=include("PDF"),
        )
        self.assert_calendar_search_keeps_time(*value, "時間")

    def test_explicit_year_grounds_seasons_and_shared_month_units(self):
        self.previous = SearchState().model_dump()
        for query, months, days in (
            ("找 2023 年秋季的海岸測量", ("09", "11"), ("01", "30")),
            ("找 2023 年 2 至 5 月的海岸測量", ("02", "05"), ("01", "31")),
        ):
            with self.subTest(query=query):
                start, end = [f"2023-{month}" for month in months]
                value, retrieval = self.turn(
                    query,
                    time_op="set",
                    time={"start": start, "end": end},
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(
                    [
                        {
                            "start": f"{start}-{days[0]}",
                            "end": f"{end}-{days[1]}",
                        }
                    ],
                    retrieval,
                )

    def test_yearless_month_edits_still_ask_without_one_closed_year(self):
        for time in (
            None,
            {"start": "2020", "end": "2024"},
            {"start": "2024", "end": None},
        ):
            with self.subTest(time=time):
                self.previous["time"] = time
                result = self.turn("把時間改成三月到六月")
                self.assert_calendar_search_keeps_time(*result, "時間")

    def test_cross_year_season_does_not_assume_a_boundary(self):
        self.previous["time"] = {"start": "2024", "end": "2024"}
        self.assert_calendar_search_keeps_time(
            *self.turn("改成秋季到冬季"), "時間"
        )

    def test_unsupported_clauses_leave_unmentioned_conditions_applied(self):
        self.previous["time"] = {"start": "2016", "end": "2016"}
        self.previous["formats"] = format_state(["CSV"], exclude=["ZIP"])
        self.previous["extensions"] = format_state(["csv"])
        for limit, retained in (
            ("工期介於 3 個月到 7 個月", "仍沿用全年範圍"),
            ("檔案大小不到 53 MB", "保留年份"),
            ("解析度要高於 1800 dpi", "保留格式"),
            ("至少 7100 筆", "保留格式"),
        ):
            with self.subTest(limit=limit):
                value, retrieval = self.unsupported_turn(
                    f"{limit}，{retained}"
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(self.previous, value["state"])
                self.assertEqual(
                    [{"start": "2016-01-01", "end": "2016-12-31"}], retrieval
                )
                self.assertIn(
                    f"未套用的條件：「{limit}」。目前無法依此篩選，未套用。",
                    value["notices"],
                )
                operations = [op for op, _, _ in self.http.backend.calls]
                self.assertEqual(1, operations.count("conversation_plan"))
                self.assertNotIn("conversation_translate", operations)

    def unsupported_turn(self, query):
        return self.turn(
            query, action="clarify", topic=None, reason="unsupported_condition"
        )

    def test_unsupported_clause_does_not_block_new_or_cleared_conditions(self):
        self.previous["time"] = {"start": "2016", "end": "2016"}
        self.previous["formats"] = format_state(["CSV"], exclude=["ZIP"])
        for edit, bounds, expected_formats in (
            (
                "2020 年",
                {"start": "2020-01-01", "end": "2020-12-31"},
                self.previous["formats"],
            ),
            (
                "改成 XLSX",
                {"start": "2016-01-01", "end": "2016-12-31"},
                format_state(["XLSX"], exclude=["ZIP"]),
            ),
            (
                "改為二月到六月",
                {"start": "2016-02-01", "end": "2016-06-30"},
                self.previous["formats"],
            ),
            (
                "取消時間，改成 XLSX",
                None,
                format_state(["XLSX"], exclude=["ZIP"]),
            ),
            ("取消格式", {"start": "2016-01-01", "end": "2016-12-31"}, None),
        ):
            with self.subTest(edit=edit):
                value, retrieval = self.unsupported_turn(
                    f"檔案不得大於 27 MB，{edit}"
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual([bounds], retrieval)
                self.assertEqual(
                    expected_formats,
                    value["search"]["applied_conditions"].get("formats"),
                )
                self.assertTrue(
                    any("27 MB" in notice for notice in value["notices"])
                )

    def test_unsupported_only_and_supported_only_keep_the_planner_question(
        self,
    ):
        for query in ("只要工期至少 3 個月", "保留年份，改成 XLSX"):
            with self.subTest(query=query):
                result = self.unsupported_turn(query)
                value, retrieved = result
                self.assertEqual("ok", value["status"])
                self.assertEqual(self.previous["time"], value["state"]["time"])
                self.assertEqual(1, len(retrieved))
                if "XLSX" in query:
                    self.assertEqual(
                        ["XLSX"], value["state"]["formats"]["include"]
                    )
                else:
                    self.assertIn("工期", "".join(value["notices"]))

    def test_partial_condition_without_topic_or_clue_still_asks(self):
        self.previous = SearchState().model_dump()
        with patch(
            "search.api.conversation.periods.sealed_bundle",
            return_value=browse_bundle(),
        ):
            value, retrieval = self.unsupported_turn("至少 540 筆，只要 XLSX")
        self.assertEqual("ok", value["status"])
        self.assertTrue(value["state"]["browse"])
        self.assertEqual(
            ["XLSX"],
            value["search"]["applied_conditions"]["formats"]["include"],
        )
        self.assertIn("540", "".join(value["notices"]))
        self.assertEqual([], retrieval)

    def test_successful_topic_change_does_not_omit_clauses(self):
        value, _ = self.turn("換查夜市分布，保留年份", topic="夜市分布")
        self.assertEqual("ok", value["status"], value)
        self.assertEqual("夜市分布", value["state"]["topic"])
        self.assertFalse(
            any("目前無法依此篩選" in n for n in value["notices"])
        )

    def test_scope_refusals_stop_a_partial_condition_search(self):
        self.previous["time"] = {"start": "2016", "end": "2016"}
        for verdict, reason in (
            ("unsafe", "unsafe"),
            ("out_of_scope", "off_topic"),
        ):
            with self.subTest(verdict=verdict):
                self.http.backend.scope = {"decision": verdict}
                reply, retrieval = self.turn("工期至少 3 個月，保留年份")
                self.assertEqual("rejected", reply["status"])
                self.assertEqual(reason, reply["reason"])
                self.assertEqual([], retrieval)

    def test_numeric_limits_keep_the_committed_conditions_on_refine(self):
        bounds = {"start": "2017-01-01", "end": "2017-12-31"}
        self.previous["time"] = {"start": "2017", "end": "2017"}
        self.previous["formats"] = format_state(["CSV"])
        for limit in (
            "掃描解析度高於 1920 像素",
            "檔案大小在 2,400 KiB 以下",
            "水庫面積介於 1500 到 2000 公頃",
        ):
            with self.subTest(limit=limit):
                value, retrieval = self.turn(
                    f"{limit}，保留格式", action="refine", topic=None
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(self.previous, value["state"])
                self.assertEqual([bounds], retrieval)
                self.assertEqual(
                    [f"未套用的條件：「{limit}」。目前無法依此篩選，未套用。"],
                    value["notices"],
                )

    def test_limits_and_topic_numbers_on_new_search(self):
        for query, limit in (
            ("找河道斷面，檔案大小 under 12 MB", "檔案大小 under 12 MB"),
            ("找河道斷面，至少 300 個資料集", "至少 300 個資料集"),
            ("find river maps, under 1700 datasets", "under 1700 datasets"),
            ("找 PM2.5 的空品監測", None),
            ("找 30 公尺高的樹", None),
            ("找 2020 年以後的潮位", None),
        ):
            with self.subTest(query=query):
                date_filter = (
                    {
                        "time_op": "set",
                        "time": {"start": "2020-01-01", "end": None},
                    }
                    if "2020" in query
                    else {}
                )
                value, _ = self.turn(query, **date_filter)
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(
                    [f"未套用的條件：「{limit}」。目前無法依此篩選，未套用。"]
                    if limit
                    else [],
                    value["notices"],
                )

    def test_bare_year_with_unit_like_topic_applies_to_both_turns(self):
        topic = "米白釉圖錄"
        for query, year, previous, plan in (
            (
                f"找 2021 {topic}，只要 CSV",
                "2021",
                SearchState(),
                {"topic": topic, "formats": include("CSV")},
            ),
            (
                f"改查 2023{topic}",
                "2023",
                SearchState(
                    topic=topic,
                    time={"start": "2021", "end": "2021"},
                    formats=format_state(["CSV"]),
                ),
                {"action": "refine", "topic": None},
            ),
        ):
            with self.subTest(query=query):
                self.previous = previous.model_dump()
                if previous.topic:
                    self.assert_calendar_search_keeps_time(
                        *self.turn(query, **plan), year
                    )
                else:
                    reply, retrieval = self.turn(query, **plan)
                    self.assertEqual("ok", reply["status"])
                    self.assertEqual([None], retrieval)
                    self.assertIn(year, "".join(reply["notices"]))
                value, retrieval = self.turn(
                    query,
                    time_op="set",
                    time={"start": year, "end": year},
                    **plan,
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(
                    [{"start": f"{year}-01-01", "end": f"{year}-12-31"}],
                    retrieval,
                )
                self.assertEqual(topic, value["state"]["topic"])
                self.assertEqual(
                    format_state(["CSV"]), value["state"]["formats"]
                )

    def test_year_before_classifier_like_topic_applies_to_both_turns(self):
        topic = "件名索引"
        self.previous = SearchState().model_dump()
        for query, year, plan in (
            (f"找 2022 {topic}", "2022", {"topic": topic}),
            (f"改查 2023{topic}", "2023", {"action": "refine", "topic": None}),
        ):
            with self.subTest(query=query):
                value, retrieval = self.turn(
                    query,
                    time_op="set",
                    time={"start": year, "end": year},
                    **plan,
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(topic, value["state"]["topic"])
                self.assertEqual(
                    [{"start": f"{year}-01-01", "end": f"{year}-12-31"}],
                    retrieval,
                )
                self.previous = value["state"]

    def test_record_count_does_not_add_a_time_condition(self):
        self.previous = SearchState().model_dump()
        for query in ("找砂洲分布，2022 筆資料", "找砂洲分布，2022筆資料"):
            with self.subTest(query=query):
                value, retrieval = self.turn(query)
                self.assertEqual("ok", value["status"], value)
                self.assertIsNone(value["state"]["time"])
                self.assertEqual([None], retrieval)
                self.assertEqual([], value["notices"])

    def test_planner_cannot_turn_a_record_count_into_a_year(self):
        self.previous = SearchState().model_dump()
        for query, count, expected in (
            ("找砂洲分布，2022 筆資料", "2022", None),
            ("找砂洲分布，2022筆資料", "2022", None),
            ("Show sandbar distribution, 2022 records", "2022", None),
            (
                "2022 年的砂洲分布，2023 筆資料",
                "2023",
                {"start": "2022-01-01", "end": "2022-12-31"},
            ),
        ):
            with self.subTest(query=query):
                value, retrieval = self.turn(
                    query,
                    time_op="set",
                    time={"start": count, "end": count},
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual([expected], retrieval)
                if expected is None:
                    self.assertIsNone(value["state"]["time"])

    def test_unsupplied_years_are_not_applied_on_first_turn(self):
        self.previous = SearchState().model_dump()
        result = self.turn(
            "找砂洲分布，2022 筆資料",
            time_op="set",
            time={"start": "2021", "end": "2022"},
        )
        response, retrieval = result
        self.assertEqual("ok", response["status"])
        self.assertEqual([None], retrieval)
        self.assertEqual([], response["notices"])

    def test_planner_cannot_turn_a_measurement_into_a_year(self):
        for intro, state in (
            ("找", SearchState()),
            (
                "改查",
                SearchState(
                    topic="地圖", time={"start": "2021", "end": "2021"}
                ),
            ),
        ):
            for unit, tail in (
                ("像素", "的圖片"),
                ("px", "的圖片"),
                ("公尺", "高的塔"),
                ("kg", "重的樣本"),
            ):
                for gap in ("", " "):
                    topic = f"2023{gap}{unit}{tail}"
                    query = f"{intro} {topic}"
                    with self.subTest(query=query):
                        self.previous = state.model_dump()
                        value, retrieval = self.turn(
                            query,
                            topic=topic,
                            time_op="set",
                            time={"start": "2023", "end": "2023"},
                        )
                        self.assertEqual("ok", value["status"], value)
                        self.assertEqual(topic, value["state"]["topic"])
                        self.assertIsNone(value["state"]["time"])
                        self.assertEqual([None], retrieval)
                        self.assertEqual([], value["notices"])

    def test_minimum_record_count_does_not_change_requested_coverage(self):
        for query, plan, bounds, count in (
            (
                "找砂洲分布，至少 2460 筆",
                {},
                {"start": "1880-01-01", "end": "2025-12-31"},
                "至少 2460 筆",
            ),
            (
                "找 2022 年全年砂洲分布，至少 2460 筆",
                {"time": {"start": "2022", "end": "2022"}, "time_op": "set"},
                {"start": "2022-01-01", "end": "2022-12-31"},
                "至少 2460 筆",
            ),
            (
                "找 2021 年全年砂洲分布，樣本規模為 2760 個測站",
                {"time": {"start": "2021", "end": "2021"}, "time_op": "set"},
                {"start": "2021-01-01", "end": "2021-12-31"},
                "樣本規模為 2760 個",
            ),
        ):
            with self.subTest(query=query):
                value, retrieval = self.turn(query, **plan)
                self.assertEqual("ok", value["status"], value)
                self.assertEqual([bounds], retrieval)
                self.assertTrue(
                    any(count in notice for notice in value["notices"])
                )
                (payload,) = [
                    p
                    for op, p, _ in self.http.backend.calls
                    if op == "retrieve"
                ]
                self.assertEqual("砂洲分布", payload["query"])
                self.assertEqual(
                    {"time": bounds} if bounds else {}, payload["conditions"]
                )

    def test_adjacent_record_limits_preserve_year_and_format(self):
        for year, limit, query in (
            ("2022", "至少 450 筆", "2022 年至少 450 筆的潮位觀測 CSV"),
            ("2022", "不少於 320 件", "2022 年 不少於 320 件的名錄，只要 CSV"),
            ("2017", "最多 1700 筆", "2017年最多 1700 筆的潮位觀測 CSV"),
            ("2022", "at least 450 records", "2022 at least 450 records CSV"),
        ):
            with self.subTest(query=query):
                reply, retrieval = self.turn(
                    query,
                    time_op="set",
                    time={"start": year, "end": year},
                    formats=include("CSV"),
                )
                self.assertEqual("ok", reply["status"], reply)
                self.assertEqual(
                    [{"start": f"{year}-01-01", "end": f"{year}-12-31"}],
                    retrieval,
                )
                self.assertEqual(
                    format_state(["CSV"]),
                    reply["search"]["applied_conditions"]["formats"],
                )
                self.assertTrue(
                    any(limit in notice for notice in reply["notices"])
                )

    def test_record_limits_leave_explicit_open_years_open(self):
        for query in (
            "2021 年以後的潮位，至少 450 筆",
            "至少從 2021 年起的潮位，最多 1700 筆",
            "2021 年至少 2 個月的潮位",
            "2021 年的潮位，不要只查這 1 個年度，至少 450 筆",
        ):
            with self.subTest(query=query):
                result = self.turn(
                    query, time_op="set", time={"start": "2021", "end": "2021"}
                )
                self.assert_calendar_search_keeps_time(*result, "2021 年")

    def test_record_count_followup_retains_the_committed_whole_year(self):
        self.previous["time"] = {"start": "2022", "end": "2022"}
        value, retrieval = self.turn(
            "維持全年，觀測數至少 2460",
            action="refine",
            topic=None,
            time_op="keep",
        )
        self.assertEqual("ok", value["status"], value)
        self.assertEqual(self.previous, value["state"])
        self.assertEqual(
            [{"start": "2022-01-01", "end": "2022-12-31"}], retrieval
        )
        self.assertIn(
            "未套用的條件：「觀測數至少 2460」。目前無法依此篩選，未套用。",
            value["notices"],
        )

    def test_cross_clause_period_scope_does_not_commit_a_year(self):
        for query, literal, year in (
            ("2021 年的潮間帶鹽度，請不要只查那一年", "2021 年", "2021"),
            ("先別限制在那一年！2023 年礫石灘地形", "2023 年", "2023"),
            ("昭和 50 年的海岸風場。不要只看這一年", "昭和 50 年", "1975"),
            ("令和 3 年林道沉積;那年並不是唯一的年份", "令和 3 年", "2021"),
            ("平成 8 年的魚塭分布。範圍不限", "平成 8 年", "1996"),
            ("請納入更晚的年度：明治 22 年的灌溉渠道", "明治 22 年", "1889"),
            ("河口水溫 2020 年（不要只看那一年）", "2020 年", "2020"),
            ("這一年並非唯一的年份。找 2021 年的堤防斷面", "2021 年", "2021"),
        ):
            with self.subTest(query=query):
                bounds = {"start": f"{year}-01-01", "end": f"{year}-12-31"}
                result = self.turn(query, time_op="set", time=bounds)
                self.assert_calendar_search_keeps_time(*result, literal)

    def test_modal_negation_does_not_narrow_committed_period(self):
        for query in (
            "2021 年的砂洲分布。不能只查那一年",
            "砂洲分布，2021 年；不應該只限那一年",
            "不可以僅看那一年，請找 2021 年砂洲分布",
            "2021 年砂洲分布、不得僅查那一年",
            "不必非得只查那一年。找 2021 年的砂洲分布",
            "不能光查看那一年\n查 2021 年的砂洲分布",
            "2021 年砂洲分布；不可以把那一年當成唯一範圍",
            "2021 年砂洲分布。不要只收錄那一年",
            "2021 年砂洲分布\n不需要只看那一年",
            "2021 年砂洲分布。並沒有必要只看那一年",
            "不應該把範圍限在那一年、2021 年的砂洲分布",
            "2021 年砂洲分布；不需要只收這一年度",
        ):
            with self.subTest(query=query):
                result = self.turn(
                    query,
                    action="refine",
                    topic=None,
                    time_op="set",
                    time={"start": "2021-01-01", "end": "2021-12-31"},
                )
                self.assert_calendar_search_keeps_time(*result, "2021 年")

    def test_affirmative_year_narrowing(self):
        for query in (
            "僅查 2021 年的砂洲分布",
            "砂洲分布只查 2021 年",
            "查 2021 年的砂洲分布，不必解釋",
            "找砂洲分布，期間限於 2021 年",
            "只要 2021 年的砂洲分布即可",
        ):
            with self.subTest(query=query):
                bounds = {"start": "2021", "end": "2021"}
                reply, retrieval = self.turn(query, time_op="set", time=bounds)
                self.assertEqual("ok", reply["status"], reply)
                self.assertEqual(bounds, reply["state"]["time"])
                self.assertEqual(
                    [{"start": "2021-01-01", "end": "2021-12-31"}], retrieval
                )

    def test_unrelated_negation_keeps_affirmative_year_narrowing(self):
        for query in (
            "只要 2021 年的砂洲分布，不必附註",
            "只要 2021 年的砂洲分布，不需要其他年份",
        ):
            with self.subTest(query=query):
                bounds = {"start": "2021", "end": "2021"}
                response, retrieval = self.turn(
                    query, time_op="set", time=bounds
                )
                self.assertEqual("ok", response["status"], response)
                self.assertEqual(bounds, response["state"]["time"])
                self.assertEqual(
                    [{"start": "2021-01-01", "end": "2021-12-31"}], retrieval
                )

    def test_commit_blocks_other_closed_periods_when_time_checks_are_bypassed(
        self,
    ):
        for query, previous, bounds in (
            (
                "2021 年 7 月的砂洲分布。不能僅查那個月",
                {"start": "1880", "end": None},
                {"start": "2021-07", "end": "2021-07"},
            ),
            (
                "找 2020 年到 2022 年的砂洲分布。不能只查看那段期間",
                {"start": None, "end": "2025"},
                {"start": "2020", "end": "2022"},
            ),
        ):
            with (
                self.subTest(query=query),
                patch(
                    "search.api.conversation.check.time._check_time",
                    side_effect=lambda plan, *_: (plan, []),
                ),
            ):
                self.previous["time"] = previous
                result = self.turn(query, time_op="set", time=bounds)
                self.assert_calendar_search_keeps_time(*result)

    def test_availability_questions_retrieve_the_written_era_date(self):
        for query, value, first, last in (
            ("令和 3 年的沼澤植群，查得到嗎？", "2021", "01-01", "12-31"),
            ("石階分布：平成 12 年，有找得到的嗎?", "2000", "01-01", "12-31"),
            ("找得到嗎？昭和 42 年的海灣底泥", "1967", "01-01", "12-31"),
            ("大正 11 年的水門位置；能找到嗎？", "1922", "01-01", "12-31"),
            ("港堤剖面,查得到明治 39 年的嗎？", "1906", "01-01", "12-31"),
            ("明治 40 年的礁岩誌。可以找到資料嗎？", "1907", "01-01", "12-31"),
            ("找不到嗎？昭和 47 年 2 月的河階圖", "1972-02", "02-01", "02-29"),
            (
                "河川鹽度（平成 9 年 6 月 12 日），找得到嗎？",
                "1997-06-12",
                "06-12",
                "06-12",
            ),
        ):
            with self.subTest(query=query):
                reply, retrieval = self.turn(query)
                self.assertEqual("ok", reply["status"], reply)
                self.assertEqual(
                    {"start": value, "end": value}, reply["state"]["time"]
                )
                year = value[:4]
                self.assertEqual(
                    [{"start": f"{year}-{first}", "end": f"{year}-{last}"}],
                    retrieval,
                )

    def test_commit_rejects_a_bypassed_literal_date_check(self):
        for query, proposed, expected in (
            ("找民國 113 年 2 月的砂洲分布", "2024", ("民國 113 年 2 月",)),
            (
                "找西元 2020 年、令和 4 年的砂洲分布",
                "2020",
                ("西元 2020 年", "令和 4 年"),
            ),
            (
                "找 2024 年 2 月到 5 月的砂洲分布",
                "2024-02",
                ("2024 年 2 月", "5 月"),
            ),
        ):
            with (
                self.subTest(query=query),
                patch(
                    "search.api.conversation.check.time._check_time",
                    side_effect=lambda plan, *_: (plan, []),
                ),
            ):
                bounds = {"start": proposed, "end": proposed}
                result = self.turn(query, time_op="set", time=bounds)
                if query == "找民國 113 年 2 月的砂洲分布":
                    value, retrieval = result
                    self.assertEqual("ok", value["status"])
                    self.assertEqual(
                        [{"start": "2024-02-01", "end": "2024-02-29"}],
                        retrieval,
                    )
                else:
                    self.assert_calendar_search_keeps_time(*result, *expected)

    def test_commit_rejects_a_bypassed_scope_check_even_when_retained(self):
        year = {"start": "2022-01-01", "end": "2022-12-31"}
        self.previous["time"] = year
        with patch(
            "search.api.conversation.check.time._check_time",
            side_effect=lambda plan, *_: (plan, []),
        ):
            result = self.turn(
                "2022 年的砂洲分布。該年並不是唯一的年度",
                action="refine",
                topic=None,
            )
        self.assert_calendar_search_keeps_time(*result, "2022 年")

    def test_file_noun_grounds_only_the_written_replacement_after_clear(self):
        self.previous["formats"] = format_state(["CSV"])
        query = "取消格式限制；改查潮溝水位，只收 PDF 的檔案"
        reply, retrieval = self.turn(
            query, topic="潮溝水位", formats=include("PDF")
        )
        self.assertEqual("ok", reply["status"], reply)
        self.assertEqual([None], retrieval)
        expected = format_state(["PDF"])
        self.assertEqual(expected, reply["state"]["formats"])
        self.assertEqual(
            expected, reply["search"]["applied_conditions"]["formats"]
        )
        value, _ = self.turn(query, topic="潮溝水位", formats=include("JSON"))
        self.assertEqual("ok", value["status"])
        self.assertNotIn(
            "JSON", (value["state"]["formats"] or format_state())["include"]
        )
