"""Exercise the Read stage with synthetic conversation turns."""

from dataclasses import FrozenInstanceError
import unittest

from search.api.conversation import extract
from search.api.conversation.contract import (
    ConditionEditRequest,
    SearchState,
    TurnRequest,
)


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

    def test_counts_and_limits(self):
        for query in ("at least 2023 records", "至少 2023 筆資料"):
            with self.subTest(query=query):
                dates = self.read_text(query).dates
                self.assertTrue(dates.quantity_limit)
                self.assertIn("2023", dates.counts[0])
                self.assertIn("2023", dates.quantity_years)

    def test_formats_and_extensions(self):
        for query in (
            "GeoJSON only, only .tiff files",
            "只要 GeoJSON，副檔名只要 .tiff",
        ):
            with self.subTest(query=query):
                text = self.read_text(query)
                self.assertEqual({"GEOJSON"}, text.files.formats)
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
