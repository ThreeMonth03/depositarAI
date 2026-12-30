"""Check how a first search handles missing topics and named formats."""

import json
from unittest.mock import patch

from depositarai.api.conversation.translation import MAX_TOPIC_CHARS
from depositarai.api.conversation.turn import file_mentions
from tests.support.dataset_fixtures import PLAN
from tests.support.dataset_fixtures import formats as format_state

from .fixtures import PlannerHTTPCase, PlanningCase, planner_requests


class ConversationHTTPTests(PlannerHTTPCase):
    def test_failed_retrieval_names_the_source_of_each_role(self):
        self.backend.plan = {**PLAN, "roles": {"CSV": "only"}}
        with self.assertRaises(AssertionError) as failure:
            self.assert_only_retrieval_conditions("找氣候 CSV，不要 PDF")
        message = str(failure.exception)
        self.assertIn("'CSV'=only (test)", message)
        self.assertIn("'PDF'=exclude (fake)", message)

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


class PlanningBoundaryTests(PlanningCase):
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
