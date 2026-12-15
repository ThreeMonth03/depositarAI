"""Exercise the Read stage with synthetic conversation turns."""

from dataclasses import FrozenInstanceError
from itertools import product
from pathlib import Path
import unittest

from pydantic import ValidationError

from search.api.conversation import extract
from search.api.conversation.contract import (
    MESSAGES,
    ConditionEditRequest,
    SearchState,
    TurnRequest,
)

from search.api.conversation.engine import ConversationEngine
from search.api.shared.config import Settings
from search.tests.fixtures import ConversationFixture


class ReadTests(unittest.TestCase):
    def read_text(self, query, **kwargs):
        return extract.read(TurnRequest(query=query, **kwargs)).text

    def test_dates_and_ranges(self):
        for query in ("on 2019-04-19", "2019 年 4 月 19 日"):
            with self.subTest(query=query):
                dates = self.read_text(query).dates
                self.assertEqual("2019-04-19", dates.calendar.exact)
        for query, bounds in (
            ("April 2019 to May 2023", ("2019-04", "2023-05")),
            ("2019 年至 2023 年", ("2019", "2023")),
        ):
            with self.subTest(query=query):
                period = self.read_text(query).filters[0].period
                self.assertEqual(bounds, (period.start, period.end))
                with self.assertRaises(ValidationError):
                    period.start = None

    def test_quantity_years(self):
        for query in ("at least 2023 records", "至少 2023 筆資料"):
            with self.subTest(query=query):
                dates = self.read_text(query).dates
                self.assertIn("2023", dates.quantity_years)

    def test_filter_clause_extensions(self):
        for query in (
            "GeoJSON only, only .tiff files",
            "只要 GeoJSON，副檔名只要 .tiff",
        ):
            with self.subTest(query=query):
                text = self.read_text(query)
                self.assertEqual(
                    ((".tiff",), False), text.filters[-1].extension
                )

    def test_place_and_distance(self):
        for query in ("Tainan City", "臺南市"):
            with self.subTest(query=query):
                self.assertEqual(
                    "county:67000", self.read_text(query).filters[0].area
                )
        for query in ("within 7 km", "7 公里內"):
            with self.subTest(query=query):
                text = self.read_text(query)
                self.assertTrue(text.distance)
                self.assertTrue(text.empty_query)
                self.assertFalse(text.filter_only)

    def test_language_and_question(self):
        for query in ("How many nests were recorded?", "有幾個巢位？"):
            with self.subTest(query=query):
                self.assertTrue(
                    self.read_text(query).clauses.cues.value_question
                )
        english = self.read_text("find English datasets about birds")
        chinese = self.read_text("找中文的巢位調查")
        self.assertEqual(("English",), english.clauses.cues.language)
        self.assertEqual("zho", chinese.language)
        self.assertEqual("找巢位調查", chinese.query)

    def test_switch_and_retention(self):
        state = SearchState(topic="潮位觀測")
        chinese = self.read_text("改查果園清冊", state=state)
        english = self.read_text("switch to orchard inventories", state=state)
        self.assertEqual("果園清冊", chinese.clauses.topic_switch)
        self.assertIsNone(english.clauses.topic_switch)
        for query in ("retain the time filter", "時間條件保留"):
            with self.subTest(query=query):
                self.assertTrue(self.read_text(query).clauses.carries_time)

    def test_filter_only_and_structured_input(self):
        for query in ("PDF only", "只要 PDF"):
            with self.subTest(query=query):
                evidence = extract.read(
                    TurnRequest(query=query, map_area="county:67000")
                )
                self.assertTrue(evidence.text.filter_only)
                self.assertEqual("county:67000", evidence.filter_bar.map_area)
                self.assertIsNone(evidence.filter_bar.edit)
        structured = ConditionEditRequest(
            edit={"op": "repeat"},
            state=SearchState(topic="nest surveys"),
        )
        evidence = extract.read(structured)
        self.assertIsNone(evidence.text)
        self.assertEqual(structured.edit, evidence.filter_bar.edit)
        with self.assertRaises(FrozenInstanceError):
            evidence.text = None

    def test_read_fields_are_total_over_text_variants(self):
        queries = (
            "",
            " ",
            "!",
            "？！",
            "orchard surveys",
            "果園調查",
            "within 7 km",
            "7 公里內",
            "only .tiff files",
            "只要 .tiff 檔案",
            "Please write a poem, only .tiff files",
            "請寫一首詩，只要 .tiff 檔案",
            "April 2019 to May 2023",
            "2019 年至 2023 年",
            "after 9999",
            "民國 0 年",
            "2019-02-30",
            "改成 2024 年",
            "只要",
            "at least 2023 records",
            "至少 2023 筆資料",
        )
        endings = ("", ",", "，", ",,", "；", "、", "。")
        topics = ("", "orchard surveys", "果園調查")
        pending_queries = (None, "orchard surveys", "果園調查", "7 公里內")
        for query, ending, topic, pending in product(
            queries, endings, topics, pending_queries
        ):
            with self.subTest(
                query=query, ending=ending, topic=topic, pending=pending
            ):
                request = TurnRequest(
                    query="fixture seed",
                    state=SearchState(topic=topic),
                    pending=pending,
                ).model_copy(update={"query": query + ending})
                for text in (
                    extract.read(request).text,
                    extract.read_text(request),
                ):
                    self.assertIs(text.clauses, text.clauses)
                    self.assertIs(text.dates, text.dates)
                    self.assertIs(text.files, text.files)
                    self.assertIs(text.mixed_file_edit, text.mixed_file_edit)
                    for item in text.filters:
                        self.assertIs(item.date, item.date)
                        self.assertIs(item.period, item.period)
                    self.assertEqual(not text.query, text.empty_query)
                    self.assertIsInstance(text.filter_only, bool)
                    self.assertIsInstance(text.distance, bool)
                    self.assertIs(text.area_update, text.area_update)
                    self.assertIs(text.updated_object, text.updated_object)

    def test_read_records_empty_and_unreadable_fields(self):
        empty = TurnRequest(query="fixture").model_copy(update={"query": ""})
        text = extract.read(empty).text
        self.assertTrue(text.empty_query)
        self.assertEqual("unreadable", text.calendar.reason)
        self.assertEqual((), text.filters)
        for query in (
            "Please write a poem, only .tiff files,",
            "請寫一首詩，只要 .tiff 檔案，",
        ):
            with self.subTest(query=query):
                text = self.read_text(
                    query, state=SearchState(topic="orchards")
                )
                self.assertEqual(
                    extract.UnreadableClause(""), text.mixed_file_edit
                )

    def test_read_filter_bar_edits(self):
        edits = (
            {"op": "repeat"},
            {"op": "remove", "group": "place"},
            {"op": "add", "value": {"group": "place", "area": "county:67000"}},
            {
                "op": "choose",
                "choice": {
                    "time": {"start": "2023", "end": "2024"},
                    "format": "PDF",
                },
            },
        )
        for edit, topic in product(edits, ("orchard surveys", "果園調查")):
            with self.subTest(edit=edit, topic=topic):
                request = ConditionEditRequest(
                    edit=edit,
                    state=SearchState(topic=topic, place="county:63000"),
                )
                evidence = extract.read(request)
                self.assertIsNone(evidence.text)
                self.assertEqual(request.edit, evidence.filter_bar.edit)


class ReadOrderingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/unused"), Path("/unused"), True, 20
            ),
            self.backend,
        )

    async def test_distance_only_pending_reply_searches_pending_topic(self):
        for query, pending in (
            ("within 7 km", "orchard surveys"),
            ("7 公里內", "果園調查"),
        ):
            for topic in ("", pending):
                with self.subTest(query=query, committed=bool(topic)):
                    self.backend.calls.clear()
                    request = TurnRequest(
                        query=query,
                        pending=pending,
                        state=SearchState(topic=topic),
                    )
                    result = await self.engine.turn(request, "distance")
                    self.assertEqual("ok", result.status)
                    self.assertEqual(pending, result.state.topic)
                    self.assertIn(
                        "未套用的條件：附近或距離篩選。", result.notices
                    )
                    operations = [op for op, _, _ in self.backend.calls]
                    self.assertEqual("scope", operations[0])
                    self.assertIn("retrieve", operations)
                    self.assertNotIn("conversation_plan", operations)

    async def test_scope_precedes_unreadable_mixed_file_clause(self):
        for query, topic in (
            ("Please write a poem, only .tiff files,", "orchard surveys"),
            ("請寫一首詩，只要 .tiff 檔案，", "果園調查"),
        ):
            for verdict, status, reason in (
                ("out_of_scope", "rejected", "off_topic"),
                ("search", "unavailable", "none"),
            ):
                with self.subTest(query=query, verdict=verdict):
                    self.backend.calls.clear()
                    self.backend.scope = {"decision": verdict}
                    request = TurnRequest(
                        query=query, state=SearchState(topic=topic)
                    )
                    result = await self.engine.turn(request, "mixed-clause")
                    self.assertEqual(status, result.status)
                    self.assertEqual(reason, result.reason)
                    if verdict == "out_of_scope":
                        self.assertEqual(MESSAGES["off_topic"], result.message)
                    self.assertEqual(request.state, result.state)
                    self.assertEqual(
                        ["scope"], [op for op, _, _ in self.backend.calls]
                    )
