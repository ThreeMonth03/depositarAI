"""Check how requests for recent data affect the topic and card order."""

from unittest.mock import patch

from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.retrieval.facets import FacetLabels
from tests.api.conversation.fixtures.search import SearchCase
from tests.support.dataset_fixtures import IDS, PLAN, report


class ColleagueSearchTests(SearchCase):
    def test_latest_reorders_bands_and_keeps_undated_datasets(self):
        topic = "海流監測"
        self.backend.plan = {**PLAN, "topic": topic}
        self.backend.retrieval = report(topic, count=5)
        dates = (
            (None, ""),
            ("2018", "2025-01-01T00:00:00"),
            (None, "2023-09-01T00:00:00"),
            (None, ""),
            ("2025", ""),
        )
        for row, (end, updated) in zip(
            self.backend.retrieval["results"], dates, strict=True
        ):
            row["temporal_coverage"] = {
                "start": end,
                "end": end,
                "status": "complete" if end else "absent",
            }
            row["metadata_modified"] = updated
        self.score([4, 3, 2, -13, -14])
        first = self.turn("找近期的海流監測資料", top_k=5)
        reply = self.turn(
            "給我最新的資料就好",
            state=first["state"],
            previous_search=first["retrieval_text"],
            top_k=5,
        )
        self.assertEqual(first["state"], reply["state"])
        self.assertEqual(MESSAGES["recency_order"], reply["followup_notice"])
        search = reply["search"]
        self.assertEqual(3, search["relevant_count"])
        self.assertEqual(
            [IDS[i] for i in (2, 1, 0, 4, 3)],
            [card["dataset_id"] for card in search["cards"]],
        )
        self.assertEqual([2, 3, 4, -14, -13], search["rerank_scores"])
        self.assertEqual(
            list(range(1, 6)), [c["rank"] for c in search["cards"]]
        )

    def test_latest_reply_preserves_an_explicit_year(self):
        year = {"start": "2023", "end": "2023"}
        self.backend.plan = {**PLAN, "kind": "refine", "topic": None}
        reply = self.turn(
            "就給我最新的資料", state={"topic": "氣候", "time": year}
        )
        self.assertEqual("ok", reply["status"])
        self.assertEqual(year, reply["state"]["time"])
        self.assertIsNotNone(reply["search"]["applied_conditions"]["time"])
        self.assertNotIn("followup_notice", reply)

    def test_latest_sorting_cues_survive_script_and_clause_boundaries(self):
        self.score([4, 3])
        for query, word, topic in (
            ("找latest潮間帶調查資料", "latest", "潮間帶調查資料"),
            (
                "Find estuary surveys, most recent first",
                "most recent",
                "estuary surveys",
            ),
            (
                "Find estuary surveys, latest first.",
                "latest",
                "estuary surveys",
            ),
        ):
            self.backend.retrieval = report(topic, count=2)
            for row, year in zip(
                self.backend.retrieval["results"],
                ("2020", "2024"),
                strict=True,
            ):
                row["temporal_coverage"] = {
                    "start": year,
                    "end": year,
                    "status": "complete",
                }
                row["metadata_modified"] = ""
            for planned in (topic, f"{word} {topic}"):
                with self.subTest(query=query, planned=planned):
                    self.backend.plan = {**PLAN, "topic": planned}
                    reply = self.turn(query, top_k=2)
                    self.assertEqual("ok", reply["status"])
                    self.assertEqual(topic, reply["state"]["topic"])
                    self.assertEqual(
                        MESSAGES["recency_order"], reply.get("followup_notice")
                    )
                    self.assertEqual(
                        [IDS[1], IDS[0]],
                        [c["dataset_id"] for c in reply["search"]["cards"]],
                    )

    def test_recency_does_not_split_subjects_or_remove_a_literal_title(self):
        for query, topic in (
            ("找最近鄰分類的資料集", "最近鄰分類"),
            ("找最近邻分类的资料集", "最近邻分类"),
            ("尋找最新穎建材專利資料", "最新穎建材專利"),
            ("寻找最新颖建材专利资料", "最新颖建材专利"),
            ("找《近期》", "近期"),
            ("找〈近期〉的資料", "近期"),
            ("Find ultrarecent isotope data", "ultrarecent isotope data"),
            ("Find LatestLab calibration data", "LatestLab calibration data"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": topic}
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertEqual([], reply["notices"])
                self.assertNotIn("followup_notice", reply)

    def test_recency_stays_out_of_topic_and_place_conditions(self):
        cases = (
            ("找", "最近的氣象資料", "氣象資料", False),
            ("找", "最近的測站", "測站", False),
            ("想查", "近期的潮位資料", "潮位資料", False),
            ("請搜尋", "最新的氣象資料", "氣象資料", True),
            ("找", "淡水區最近的氣象資料", "氣象資料", False),
            ("Find ", "recent weather data", "weather data", False),
            ("Find the ", "latest weather data", "weather data", True),
            ("Find the ", "most recent weather data", "weather data", True),
        )
        self.score([3, 2, -13])
        with patch.object(FacetLabels, "supports_place", True):
            for asking, planned, topic, latest in cases:
                with self.subTest(planned=planned):
                    self.assert_recency_search(
                        asking + planned, planned, topic, latest
                    )

    def assert_recency_search(
        self, query: str, planned: str, topic: str, latest: bool
    ):
        self.backend.calls.clear()
        preferred = "淡水區" in query
        roles = (
            {"1": "include", "2": "include"} if preferred else {"1": "include"}
        )
        self.backend.plan = {**PLAN, "topic": planned, "roles": roles}
        text = f"淡水 {topic}" if preferred else topic
        self.backend.retrieval = report(text, count=3)
        reply = self.turn(query, top_k=3)
        self.assertEqual("ok", reply["status"])
        self.assertEqual(topic, reply["state"]["topic"])
        self.assertEqual(
            "prefer:65000100" if preferred else None,
            reply["state"].get("place"),
        )
        self.assertIsNone(reply["state"]["time"])
        self.assertEqual(2, reply["search"]["relevant_count"])
        self.assertEqual(
            MESSAGES["recency_order"] if latest else None,
            reply.get("followup_notice"),
        )
        notices = []
        if not latest:
            word = next(
                value for value in ("最近", "近期", "recent") if value in query
            )
            notices.append(f"未套用的條件：{word}。")
        self.assertEqual(notices, reply["notices"])
        (retrieval,) = [
            p for op, p, _ in self.backend.calls if op == "retrieve"
        ]
        self.assertEqual(text, retrieval["query"])
        self.assertEqual({}, retrieval["conditions"])
        self.assertEqual(
            1, sum(op == "conversation_plan" for op, *_ in self.backend.calls)
        )

    def test_recency_cleanup_keeps_a_literal_title(self):
        topic = 'water measurements from "Recent Forecasts"'
        query = f"Find the latest {topic}"
        self.backend.plan = {**PLAN, "topic": "latest " + topic}
        self.backend.retrieval = report(topic)
        reply = self.turn(query)
        self.assertEqual("ok", reply["status"])
        self.assertEqual(topic, reply["state"]["topic"])
