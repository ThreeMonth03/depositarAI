"""Check when a search needs a notice or a reply about file contents."""

from unittest.mock import patch

from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.retrieval.facets import FacetLabels
from tests.api.conversation.fixtures.search import SearchCase
from tests.support.dataset_fixtures import PLAN, searched_as_text


class ColleagueSearchTests(SearchCase):
    def test_cross_period_request_gets_one_notice(self):
        for period in ("2003-04 and 2021", "2003 and 2021"):
            with self.subTest(period=period):
                query = f"Find marsh bird surveys covering both {period}."
                self.backend.plan = {**PLAN, "topic": "marsh bird surveys"}
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertIsNone(reply["state"]["time"])
                self.assertEqual(1, len(reply["notices"]))
                for year in period.split(" and "):
                    self.assertIn(year, reply["notices"][0])

    def test_distance_notice_needs_a_distance_or_anchor(self):
        omitted = "未套用的條件：半徑 4 公里內。"
        for query, topic, roles, notices in (
            ("查氣象站資料有沒有座標", "氣象站", {}, []),
            (
                "找水庫入口半徑 4 公里內的雨量站",
                "雨量站",
                {"1": "include"},
                [omitted],
            ),
            (
                "查基隆附近的潮位站",
                "潮位站",
                {"1": "include"},
                [searched_as_text("基隆")],
            ),
            (
                "Find tides around Orchid Island",
                "tides",
                {"1": "include"},
                [searched_as_text("Orchid Island")],
            ),
        ):
            with (
                self.subTest(query=query),
                patch.object(FacetLabels, "supports_place", False),
            ):
                self.backend.plan = {**PLAN, "topic": topic, "roles": roles}
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(notices, reply["notices"])

    def test_file_rows_keep_the_search_state_without_a_second_search(self):
        self.backend.plan = {**PLAN, "topic": "海流觀測"}
        first = self.turn("找海流觀測資料")
        for query in (
            "請列出這份 CSV 檔案的第 42 列到第 64 列",
            "Show me rows 4 to 7 from this CSV檔",
            "請顯示CSV檔的第4列到第7列",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                reply = self.turn(
                    query,
                    state=first["state"],
                    previous_search=first["retrieval_text"],
                )
                self.assertEqual(first["state"], reply["state"])
                self.assertEqual("file_contents_unavailable", reply["reason"])
                self.assertEqual(
                    MESSAGES["file_contents_unavailable"], reply["message"]
                )
                self.assertNotIn("followup_notice", reply)
                self.assertIsNone(reply["search"])
                self.assertEqual(
                    ["scope"], [op for op, *_ in self.backend.calls]
                )

    def test_ordinary_searches_have_no_new_notices(self):
        for query in (
            "找各港口平均潮高資料",
            "找翠湖水庫和青潭水庫的水質監測資料",
            "想找跟農業相關的資料",
            "資料和數據哪個？",
            "我們跟他們誰？",
            "找有 40 到 60 列的觀測表",
            "找《最新消息》這份典藏資料",
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": query}
                reply = self.turn(query, state={"topic": "氣候"})
                self.assertEqual("ok", reply["status"])
                self.assertEqual([], reply["notices"])
                self.assertNotIn("followup_notice", reply)
                self.assertNotIn("comparison_visible_count", reply)
