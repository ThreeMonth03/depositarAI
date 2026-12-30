"""Check how a comparison finds both subjects and opens their cards."""

from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.search import SearchCase
from tests.support.dataset_fixtures import IDS, PLAN, report


class ColleagueSearchTests(SearchCase):
    def test_direct_value_returns_datasets_and_keeps_the_year(self):
        self.backend.plan = {
            **PLAN,
            "topic": "東岸平均潮位",
            "roles": {"2022 年": "include"},
        }
        reply = self.turn("東岸 2022 年的平均潮位是多少公分？")
        self.assertEqual("ok", reply["status"])
        self.assertEqual(
            {"start": "2022", "end": "2022"}, reply["state"]["time"]
        )
        self.assertEqual(
            MESSAGES["direct_value_unavailable"], reply["followup_notice"]
        )
        self.assertTrue(reply["search"]["cards"])

    def test_comparison_recovers_both_names_in_one_search(self):
        cases = (
            (
                "青潭水庫的水質較好還是翠湖水庫好？",
                "青潭水庫 水質",
                "翠湖水庫",
                "青潭水庫水質監測",
                "翠湖測站水質監測",
            ),
            (
                "淡水河和基隆河哪條比較乾淨？",
                "淡水河 水質",
                "基隆河",
                "淡水河水質監測",
                "基隆流域觀測",
                {"基隆": "include"},
            ),
            (
                "臺北市跟宜蘭縣，誰的雨量較高？",
                "台北市 雨量",
                "宜蘭縣",
                "台北市雨量監測",
                "宜蘭雨量站",
                {"臺北市": "include", "宜蘭縣": "include"},
            ),
            (
                "東湖站比南門測站的臭氧濃度較高嗎？",
                "東湖站 臭氧",
                "南門測站",
                "東湖站空氣品質",
                "南門臭氧濃度",
            ),
            (
                "比較青潭國小與翠湖國小的學生人數",
                "青潭國小 學生人數",
                "翠湖國小",
                "青潭國小學生人數",
                "翠湖學生名冊統計",
            ),
            (
                "黑面琵鷺、台灣藍鵲哪個族群數量較多？",
                "黑面琵鷺 族群",
                "台灣藍鵲",
                "黑面琵鷺族群調查",
                "台灣藍鵲觀察紀錄",
            ),
            (
                "臺灣師大或台灣科大，哪所學校的學生較多？",
                "臺灣師大 學生人數",
                "台灣科大",
                "台灣師大學生人數",
                "台灣科大學生人數",
            ),
            (
                "玉山主峰比雪山主峰高嗎？",
                "玉山主峰 海拔",
                "雪山主峰",
                "玉山主峰地形資料",
                "雪山主峰地形資料",
            ),
            (
                "Red River or Blue Creek: which is cleaner?",
                "Red River water quality",
                "Blue Creek",
                "Red River monitoring",
                "BLUE CREEK water quality",
            ),
        )
        self.score([3, -13, -14])
        for query, topic, missing, first_title, second_title, *roles in cases:
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.assert_comparison(
                    query, topic, missing, first_title, second_title, *roles
                )

    def assert_comparison(
        self,
        query: str,
        topic: str,
        missing: str,
        first_title: str,
        second_title: str,
        roles: dict[str, str] | None = None,
    ):
        full_topic = f"{topic} {missing}"
        self.backend.plan = {**PLAN, "topic": full_topic, "roles": roles or {}}
        self.backend.retrieval = report(None, count=3)
        rows = self.backend.retrieval["results"]
        rows[0]["title"] = first_title
        rows[1]["title"] = second_title
        reply = self.turn(query, top_k=3)
        self.assertEqual("ok", reply["status"])
        self.assertEqual(
            MESSAGES["direct_value_unavailable"], reply["followup_notice"]
        )
        self.assertEqual(full_topic, reply["state"]["topic"])
        (retrieval,) = [
            p for op, p, _ in self.backend.calls if op == "retrieve"
        ]
        # The words of the comparison can follow both names.
        self.assertTrue(retrieval["query"].startswith(full_topic))
        self.assertEqual(
            1, sum(op == "conversation_plan" for op, *_ in self.backend.calls)
        )
        search = reply["search"]
        self.assertEqual(1, search["relevant_count"])
        self.assertEqual(2, reply["comparison_visible_count"])
        self.assertEqual(
            IDS[:2],
            [c["dataset_id"] for c in search["cards"][:2]],
        )

    def test_comparison_titles_require_distinct_names_or_valid_short_forms(
        self,
    ):
        cases = (
            ("淡水河和新河哪條較長？", "淡水河 新河", "淡水河", "新流域觀測"),
            ("東湖站和東湖測站誰較高？", "東湖站 東湖測站", "東湖站", "東湖"),
            (
                "東灣港區和北灣港區誰較深？",
                "東灣港區 北灣港區",
                "東灣港區",
                "北灣水質",
            ),
            (
                "Alpha or Beta: which is higher?",
                "Alpha Beta",
                "Alpha",
                "Betamax",
            ),
        )
        self.score([3, -13, -14])
        for query, topic, first_title, second_title in cases:
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": topic}
                self.backend.retrieval = report(None, count=3)
                rows = self.backend.retrieval["results"]
                rows[0]["title"] = first_title
                rows[1]["title"] = second_title
                # The full second name at rank 3 is the first usable match.
                rows[2]["title"] = topic
                reply = self.turn(query, top_k=3)
                self.assertEqual(3, reply["comparison_visible_count"])

    def test_a_comparison_opens_cards_of_the_first_page_only(self):
        topic = "東灣港區 北灣港區"
        self.backend.plan = {**PLAN, "topic": topic}
        for rank, expected in ((10, 10), (11, None), (20, None)):
            with self.subTest(rank=rank):
                self.backend.retrieval = report(None, count=20)
                rows = self.backend.retrieval["results"]
                rows[0]["title"] = "東灣港區"
                rows[rank - 1]["title"] = "北灣港區"
                self.score([3, *range(-10, -29, -1)])
                query = "東灣港區和北灣港區誰較深？"
                first = self.turn(query, top_k=10)
                reply = self.fixture.client.post(
                    "/v1/turn",
                    headers=self.fixture.headers,
                    json={
                        "edit": {"op": "repeat"},
                        "state": first["state"],
                        "retrieval_text": first["retrieval_text"],
                        "previous_message": query,
                        "top_k": 20,
                    },
                )
                self.assertEqual(200, reply.status_code, reply.text)
                longer = reply.json()
                self.assertEqual(20, len(longer["search"]["cards"]))
                for listed in (first, longer):
                    self.assertEqual(
                        expected, listed.get("comparison_visible_count")
                    )

    def test_a_comparison_counts_the_cards_in_the_order_on_the_page(self):
        topic = "東灣港區 北灣港區"
        self.backend.retrieval = report(topic, count=7)
        rows = self.backend.retrieval["results"]
        rows[0]["title"], rows[6]["title"] = "東灣港區", "北灣港區"
        self.score([3, *range(-10, -16, -1)])
        for shown, expected in (([], 7), ([IDS[0], IDS[4], IDS[6]], 3)):
            with self.subTest(shown=shown):
                reply = self.fixture.client.post(
                    "/v1/turn",
                    headers=self.fixture.headers,
                    json={
                        "edit": {"op": "repeat"},
                        "state": SearchState(topic=topic).model_dump(),
                        "previous_message": "東灣港區和北灣港區誰較深？",
                        "previous_dataset_ids": shown,
                        "top_k": 20,
                    },
                )
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertEqual(
                    expected, reply.json()["comparison_visible_count"]
                )

    def test_comparison_artifact_is_a_catalogue_subject(self):
        for artifact in ("比較報告", "比较表", "比較圖表"):
            with self.subTest(artifact=artifact):
                topic = f"港口 漁船 {artifact}"
                self.backend.plan = {**PLAN, "topic": topic}
                reply = self.turn(f"請提供港口與漁船的{artifact}")
                self.assertEqual("ok", reply["status"])
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertEqual([], reply["notices"])
                self.assertNotIn("followup_notice", reply)

    def test_comparison_keeps_both_mixed_script_names(self):
        self.score([3, -13, -14])
        self.assert_comparison(
            "比較Alpha站和Beta站的水位",
            "Alpha站水位",
            "Beta站",
            "Alpha站水位",
            "Beta站水位",
        )

    def test_approximate_quantity_in_a_dataset_search_is_not_a_value_request(
        self,
    ):
        self.backend.plan = {**PLAN, "topic": "冷庫"}
        reply = self.turn("好幾個漁會共用一處冷庫，有那座冷庫的資料嗎？")
        self.assertEqual("ok", reply["status"])
        self.assertNotIn("followup_notice", reply)
