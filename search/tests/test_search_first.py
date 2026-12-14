"""The HTTP turn applies readable filters and reports omissions in one turn."""

import unittest
from unittest.mock import patch

from search.api.conversation import engine
from search.api.retrieval.engine import RetrievalEngine
from search.tests.fixtures import (
    IDS,
    PLAN,
    ConversationHTTPFixture,
    browse_bundle,
    include,
)


class SearchFirstHTTPTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ConversationHTTPFixture(self)
        self.backend = self.fixture.backend
        self.bundle = browse_bundle()
        self.enterContext(
            patch.object(
                engine.periods, "sealed_bundle", return_value=self.bundle
            )
        )
        self.enterContext(
            patch(
                "search.api.retrieval.index.sealed_bundle",
                return_value=self.bundle,
            )
        )
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def search(self, query, **kwargs):
        reply = self.fixture.turn(query=query, **kwargs)
        self.assertEqual(200, reply.status_code, reply.text)
        value = reply.json()
        self.assertEqual("ok", value["status"])
        self.assertEqual("none", value["reason"])
        self.assertIsNotNone(value["search"])
        return value

    def test_pdf_first_and_topic_next_preserve_the_format(self):
        # These are the three planner replies in the parent HTTP reproduction.
        for fields in ({"formats": include("PDF")}, {"formats": "keep"}, {}):
            with self.subTest(fields=fields):
                base = {k: v for k, v in PLAN.items() if k != "formats"}
                self.backend.plan = {**base, "topic": "pdf", **fields}
                self.backend.calls.clear()
                first = self.search("pdf", top_k=3)
                self.assertTrue(first["state"]["browse"])
                self.assertEqual("", first["state"]["topic"])
                self.assertEqual([], first["notices"])
                self.assertIsNone(first.get("followup_notice"))
                self.assertEqual(
                    ["PDF"],
                    first["search"]["applied_conditions"]["formats"][
                        "include"
                    ],
                )
                self.assertEqual(
                    [IDS[3], IDS[1], IDS[0]],
                    [card["dataset_id"] for card in first["search"]["cards"]],
                )
                self.assertEqual(
                    ["scope"], [op for op, _, _ in self.backend.calls]
                )

                self.backend.plan = {**PLAN, "topic": "河川水質"}
                second = self.search("河川水質", state=first["state"])
                self.assertEqual("河川水質", second["state"]["topic"])
                self.assertEqual(
                    first["state"]["formats"], second["state"]["formats"]
                )

    def test_topic_only_search_has_no_conditions(self):
        for plan in (
            {**PLAN, "topic": "河川水質"},
            {
                **PLAN,
                "topic": "河川水質",
                "formats": include("CSV"),
                "time_op": "set",
                "time": {"start": "1990", "end": "2000"},
            },
            {
                **PLAN,
                "action": "clarify",
                "topic": None,
                "reason": "missing_topic",
            },
        ):
            with self.subTest(plan=plan):
                self.backend.plan = plan
                value = self.search("河川水質")
                self.assertEqual("河川水質", value["state"]["topic"])
                self.assertIsNone(value["search"]["applied_conditions"])
                self.assertEqual([], value["notices"])

    def test_filter_edits_and_place_and_year_have_no_topic_hint(self):
        first = self.search("2020年，臺南")
        self.assertEqual([], first["notices"])
        self.assertEqual(
            "county:67000", first["search"]["applied_conditions"]["place"]
        )
        self.assertEqual(
            "2020-01-01",
            first["search"]["applied_conditions"]["time"]["start"],
        )
        self.assertEqual(
            [IDS[3], IDS[2], IDS[0], IDS[4]],
            [card["dataset_id"] for card in first["search"]["cards"]],
        )
        edited = self.fixture.client.post(
            "/v1/turn",
            headers=self.fixture.headers,
            json={
                "edit": {"op": "remove", "group": "place"},
                "state": first["state"],
            },
        )
        self.assertEqual(200, edited.status_code, edited.text)
        changed = edited.json()
        self.assertTrue(changed["state"]["browse"])
        self.assertIsNone(changed["search"]["applied_conditions"]["place"])
        self.assertEqual(
            first["search"]["applied_conditions"]["time"],
            changed["search"]["applied_conditions"]["time"],
        )

    def test_open_relative_filter_has_the_resolved_endpoint(self):
        value = self.search(
            "until last year",
            context={
                "reference_time": "2026-12-14T01:00:00Z",
                "timezone": "Asia/Taipei",
            },
        )
        time = value["search"]["applied_conditions"]["time"]
        self.assertIsNone(time["start"])
        self.assertEqual("2025-12-31", time["end"])
        self.assertEqual([], value["notices"])

    def test_complete_filter_lists_keep_all_readable_operands(self):
        result = self.search("PDF、2020 年、臺南", top_k=3)
        self.assertEqual([], result["notices"])
        self.assertEqual(
            [IDS[3], IDS[0], IDS[4]],
            [card["dataset_id"] for card in result["search"]["cards"]],
        )
        result = self.search("CSV, PDF", top_k=3)
        self.assertEqual([], result["notices"])
        self.assertEqual(
            ["CSV", "PDF"],
            result["search"]["applied_conditions"]["formats"]["include"],
        )

    def test_file_extension_and_place_form_a_complete_filter(self):
        self.bundle.condition_metadata[IDS[2]]["resource_evidence"] = [
            {
                "declared": "CSV",
                "extensions": ["csv"],
                "link": None,
                "content": None,
            }
        ]
        result = self.search("只要副檔名 .csv、臺南")
        self.assertTrue(result["state"]["browse"])
        self.assertEqual([], result["notices"])
        applied = result["search"]["applied_conditions"]
        self.assertEqual(["csv"], applied["extensions"]["include"])
        self.assertEqual("county:67000", applied["place"])
        self.assertEqual(
            [IDS[2]],
            [card["dataset_id"] for card in result["search"]["cards"]],
        )

    def test_time_repair_and_omission_keep_the_other_filter(self):
        self.backend.plan = {
            **PLAN,
            "topic": "雨量",
            "formats": include("PDF"),
        }
        cases = (
            (
                "查2025年3月到2020年的雨量，PDF",
                "2020-01-01",
                "已改為 2020 年～2025 年 3 月。",
            ),
            ("找113年的雨量，PDF", "2024-01-01", "113年已換算為西元 2024。"),
            ("找昭和70年的雨量，PDF", None, "日期無效，未套用「昭和70年」。"),
            ("找最近的雨量，PDF", None, "未套用的搜尋期間：最近。"),
        )
        for query, start, notice in cases:
            with self.subTest(query=query):
                value = self.search(query)
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["PDF"], applied["formats"]["include"])
                self.assertEqual(start, (applied["time"] or {}).get("start"))
                self.assertIn(notice, value["notices"])

    def test_reversed_coverage_edits_keep_the_committed_topic_and_files(self):
        state = {
            "topic": "河川水質",
            "time": {"start": "2024", "end": "2024"},
            "formats": {"mode": "any", "include": ["PDF"], "exclude": []},
        }
        self.backend.plan = {**PLAN, "topic": "coverage", "formats": "clear"}
        cases = (
            (
                "Use November 2023 to 2016 instead",
                "2016-01-01",
                "2023-11-30",
                [],
                "已改為 2016 年～2023 年 11 月。",
            ),
            (
                "Change the coverage from December 2024 through 2019 "
                "instead and exclude ZIP",
                "2019-01-01",
                "2024-12-31",
                ["ZIP"],
                "已改為 2019 年～2024 年 12 月。",
            ),
        )
        for query, start, end, excluded, notice in cases:
            with self.subTest(query=query):
                value = self.search(query, state=state)
                self.assertEqual(state["topic"], value["state"]["topic"])
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["PDF"], applied["formats"]["include"])
                self.assertEqual(excluded, applied["formats"]["exclude"])
                self.assertEqual(start, applied["time"]["start"])
                self.assertEqual(end, applied["time"]["end"])
                self.assertEqual([notice], value["notices"])

    def test_ambiguous_place_stays_in_retrieval_text(self):
        self.backend.plan = {**PLAN, "topic": "道路"}
        value = self.search("找中正區的道路")
        self.assertIn("中正區", value["retrieval_text"]["query"])
        self.assertIsNone(value["search"]["applied_conditions"])
        self.assertEqual(
            ["中正區有臺北市和基隆市兩處，可在地區選單指定"], value["notices"]
        )
        value = self.search("中正區")
        self.assertEqual("中正區", value["retrieval_text"]["query"])
        self.assertIsNone(value["search"]["applied_conditions"])
        self.assertEqual(
            ["中正區有臺北市和基隆市兩處，可在地區選單指定"], value["notices"]
        )

    def test_invented_distance_does_not_get_an_omission_notice(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "location_not_supported",
        }
        value = self.search("找河川水質")
        self.assertEqual([], value["notices"])

    def test_omitted_year_is_reported_once(self):
        self.backend.plan = {**PLAN, "topic": "river crossing maps"}
        value = self.search("Find maps for a river crossing in 1661")
        self.assertIsNone(value["state"]["time"])
        self.assertEqual(["未套用的條件：1661 年。"], value["notices"])

    def test_invented_time_and_format_do_not_undo_a_prior_filter(self):
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("ZIP"),
            "time_op": "set",
            "time": {"start": "2000", "end": "2000"},
        }
        state = {
            "topic": "雨量",
            "formats": {"mode": "any", "include": ["PDF"], "exclude": []},
        }
        value = self.search("繼續查測站的雨量", state=state)
        applied = value["search"]["applied_conditions"]
        self.assertEqual(state["formats"], applied["formats"])
        self.assertIsNone(applied["time"])
        self.assertEqual([], value["notices"])

    def test_the_three_blocking_categories(self):
        cases = (
            ("pdf", "unsafe", "rejected", "unsafe"),
            ("寫一首詩", "out_of_scope", "rejected", "off_topic"),
            (
                "比較第二筆 CSV 裡各站的平均值",
                "search",
                "clarification_required",
                "unsupported_condition",
            ),
        )
        for query, verdict, status, reason in cases:
            with self.subTest(query=query):
                self.backend.scope = {"decision": verdict}
                value = self.fixture.turn(query=query).json()
                self.assertEqual(
                    (status, reason), (value["status"], value["reason"])
                )
                self.assertIsNone(value["search"])

    def test_unreadable_conditions_leave_a_readable_format(self):
        self.backend.plan = {
            **PLAN,
            "topic": "潮位測站",
            "formats": include("CSV"),
        }
        for query, notice in (
            ("找765年潮位測站，只要CSV", "765年"),
            ("找5公里內的潮位測站，只要CSV", "距離"),
            ("找座標(25,121)半徑0公尺的潮位測站，只要CSV", "半徑"),
            ("找潮位測站，只要CSV，檔案小於 4 MB", "4 MB"),
        ):
            with self.subTest(query=query):
                value = self.search(query)
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["CSV"], applied["formats"]["include"])
                self.assertIsNone(applied["time"])
                self.assertIsNone(applied["place"])
                self.assertIn(notice, "".join(value["notices"]))

    def test_alternative_groups_report_the_approximation(self):
        self.backend.plan = {**PLAN, "topic": "潮位測站"}
        value = self.search("找潮位測站2020年的CSV或2021年的PDF")
        applied = value["search"]["applied_conditions"]
        self.assertEqual(["CSV", "PDF"], applied["formats"]["include"])
        self.assertEqual("2020-01-01", applied["time"]["start"])
        self.assertEqual("2021-12-31", applied["time"]["end"])
        self.assertIn("目前一次只能用一組條件", value["condition_warning"])
