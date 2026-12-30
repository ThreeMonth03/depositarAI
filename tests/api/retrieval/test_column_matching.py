"""Check how column names match words, units and codes in a query."""

import unittest

from depositarai.api.retrieval.cards import ColumnQuery
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.catalog.search_terms import column_words


class RetrievalTests(unittest.TestCase):
    def test_a_name_of_one_character_matches_only_as_a_whole(self):
        for request in (
            RetrievalRequest(query="砷", query_en=["arsenic"]),
            RetrievalRequest(query="arsenic", query_zh="砷"),
        ):
            with self.subTest(query=request.query):
                match = ColumnQuery(request.query, request)
                headers = ["砷", "砷化物", "Arsenic (mg/L)", "鉛"]
                self.assertEqual([0, 2], match.matches(headers))
                self.assertEqual([], match.matches(["砷化物", "總砷量"]))

    def test_column_matches_keep_letters_and_marks(self):
        columns = ["cafè", "cafe\u0301", "हिन्दी", "हिंदी", "Ελληνικά"]
        self.assertEqual(column_words("हिन्दी"), ("हिन्दी",))
        self.assertEqual(column_words("水溫PM2.5"), ("水溫", "PM2.5"))
        for query, index in (("café", 1), ("हिन्दी", 2), ("ΕΛΛΗΝΙΚΆ", 4)):
            match = ColumnQuery(query, RetrievalRequest(query=query))
            self.assertEqual(match.matches(columns), [index])

    def test_column_words_preserve_codes_and_original_headers(self):
        columns = ["waterTempC", "pH", "PM2.5", "PM10", "水溫"]
        for query, expected in (
            ("water temperature", [0]),
            ("water temperature 水溫", [4]),
            ("pH PM2.5", [1, 2]),
            ("p h pm 2 5", []),
        ):
            match = ColumnQuery(query, RetrievalRequest(query=query))
            self.assertEqual(expected, match.matches(columns))

    def test_current_words_reserve_places_before_the_topic(self):
        topic = RetrievalRequest(query="water temperature", query_zh="水溫")
        columns = ["水溫", "waterTempC", "station", "station [id]", "depth"]
        for literal, expected in (
            ("station", [1, 2, 3]),
            ("station depth", [2, 3, 4]),
            ("depth", [0, 1, 4]),
            ("CSV only", [0, 1]),
        ):
            with self.subTest(literal=literal):
                self.assertEqual(
                    expected,
                    ColumnQuery(literal, topic, saved=topic).matches(columns),
                )

    def test_longer_chinese_header_beats_its_parts(self):
        for query, headers in (
            ("各縣市人口密度資料", ["縣市", "人口", "密度", "人口密度"]),
            ("找地下水位資料", ["地下", "水位", "下水", "地下水位"]),
        ):
            match = ColumnQuery(query, RetrievalRequest(query=query))
            self.assertEqual([3], match.matches(headers))

    def test_units_belong_to_their_written_codes(self):
        for query in ("DO in mg/L", "找DO（mg/L）資料", "DO [mg/L]"):
            match = ColumnQuery(query, RetrievalRequest(query=query))
            headers = ["DO (mg)", "DO (mg/L)", "DO (L)"]
            self.assertEqual([1], match.matches(headers))
            self.assertEqual([], match.matches([headers[0], headers[2]]))

        query = "DO in mg/L and TP in mg"
        match = ColumnQuery(query, RetrievalRequest(query=query))
        self.assertEqual(
            [1, 2],
            match.matches(["DO (mg)", "DO (mg/L)", "TP (mg)", "TP (mg/L)"]),
        )
        self.assertEqual([], match.matches(["DO (mg)", "TP (mg/L)"]))
        self.assertEqual([], match.matches(["DO (mg/L/s)", "TP (mg/m)"]))

    def test_column_evidence_excludes_units_and_weak_words(self):
        for query, headers, expected in (
            ("Do you have a file?", ["DO", "chlorophyll-a", "file"], None),
            ("a and the", ["A", "and", "the"], None),
            ("if there will be", ["if", "there", "will", "be"], None),
            ("Do you have DO?", ["DO (%)", "DO (mg/L)"], None),
            ("TP [mg/L]", ["TP (mg/L)", "TP [%]"], [0]),
            ("WS [cm]", ["WS (m)", "WS (cm)"], [1]),
            ("DO (mg/L)", ["DO (mg/l)", "DO (mg/L)"], [1]),
            ("chlorophyll b", ["chlorophyll-a"], None),
            (
                "When was water level recorded?",
                ["recorded", "water level"],
                [1],
            ),
            ("Where is it?", ["SST [s]", "it", "is"], None),
            (
                "leaf area index",
                [
                    "index",
                    "leaf area",
                    "Leaf Area Index",
                    "leaf_area_index [m2]",
                ],
                [2, 3],
            ),
            (
                "water temperature",
                ["temperature", "water_temperature", "Water Temperature [°C]"],
                [1, 2],
            ),
            ("pH", ["pH", "pH (1)", "pH [1]", "pH [2]"], [0, 1, 2]),
            ("mg/L", ["oxygen [mg/L]", "depth (mg/L)"], None),
            ("DO in mg/L", ["DO (%)", "DO [mg/L]"], [1]),
            ("chlorophyll a", ["chlorophyll-b", "chlorophyll-a"], [1]),
            (
                "peak wind speed",
                ["speed", "wind", "wind speed", "Peak_wind_speed (km/h)"],
                [3],
            ),
            ("water quality", ["water", "water_depth", "water quality"], [2]),
        ):
            with self.subTest(query=query):
                match = ColumnQuery(query, RetrievalRequest(query=query))
                self.assertEqual(expected or [], match.matches(headers))
