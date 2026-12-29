"""Read deterministic cues and check planner prompt examples."""

import unittest

from depositarai.api.conversation import cues
from depositarai.api.conversation.turn.operands import bare_recent_spans
from tests.support.conversation_http import RESEARCH_QUERY


class ContractTests(unittest.TestCase):
    def test_bare_recent_is_not_a_model_guessed_date(self):
        for query in (
            "最近氣候資料",
            "近期的水質",
            "recent climate datasets",
            "Recently",
        ):
            self.assertTrue(list(bare_recent_spans(query)))
        for query in (
            "最近三年水質",
            "最近 3 年",
            "近期30天",
            "recent three years",
            "去年",
            "2025年",
            "secret",
        ):
            self.assertFalse(list(bare_recent_spans(query)))

    def test_recency_paired_with_a_duration_or_own_activity(self):
        # A rolling duration ends today, so it keeps what 最近 asks for;
        # 最近 telling the user's own activity is no time condition.
        for query in (
            RESEARCH_QUERY,
            "我最近在寫論文，要找珊瑚白化的資料",
            "老師最近在研究颱風，要雨量資料",
            "找最近的雨量資料，近五年就好",
        ):
            with self.subTest(query=query):
                self.assertFalse(list(bare_recent_spans(query)))
        # Bare recency, or recency beside a named period or one date that
        # could leave it out, is still asked about.
        for query in (
            "找最近的氣象資料",
            "最近在台北發生的地震資料",
            "我今天想找最近的雨量資料",
            "找最近的雨量資料，跟2020年比較",
        ):
            with self.subTest(query=query):
                self.assertTrue(list(bare_recent_spans(query)))


class CueTests(unittest.TestCase):
    def test_a_hash_reference_must_agree_with_the_ordinal(self):
        for query in (
            "Do the first dataset and #2 have the same format?",
            "第一筆和 #2 的格式一樣嗎",
            "#2 and the first dataset",
            "Compare the first dataset and #2 PDF files",
        ):
            with self.subTest(query=query):
                self.assertIsNone(cues.stated_rank(query))
        self.assertEqual(2, cues.stated_rank("the second dataset, #2"))
        self.assertEqual(
            1, cues.stated_rank("first dataset for station number 2")
        )

    def test_two_spellings_of_one_place_are_no_comparison(self):
        for text, names in (
            ("臺北和台北哪個好", ()),
            ("臺北和高雄哪個好", ("臺北", "高雄")),
        ):
            with self.subTest(text=text):
                self.assertEqual(names, cues.comparison_entities(text))

    def test_file_contents_cues_distinguish_metadata_and_value_questions(self):
        for query, expected in (
            ("第二筆的格式是什麼", False),
            ("這份資料是 CSV 嗎？", False),
            ("找名為「stations.csv」的資料集", False),
            ("再找說明這個資料集有哪些欄位的文件", False),
            ("依這個資料集的內容找其他版本好嗎？", False),
            ("能根據這個資料集的內容搜尋類似資料嗎？", False),
            ("算一下「stations.csv」的平均值", True),
            ("幫我算平均值", True),
            ("第二筆有提到如何安裝嗎？", True),
            ("這份資料有「氣溫」欄位嗎？", True),
            ("What is the schema of this dataset?", True),
        ):
            with self.subTest(query=query):
                self.assertEqual(expected, cues.asks_file_contents(query))

    def test_a_request_for_code_can_name_two_languages(self):
        for query, expected in (
            ("寫程式", True),
            ("寫Python爬蟲程式", True),
            ("用 pandas 寫一個 Python pandas 程式", True),
            ("寫 Python pandas numpy 程式", False),
            ("寫水質報告", False),
            # Splitting the word in every way needs minutes for this input.
            (f"用{'寫a' * 2_000}", False),
        ):
            with self.subTest(query=query[:40]):
                self.assertEqual(expected, cues.requests_code(query))

    def test_a_quoted_or_approximate_number_asks_for_no_value(self):
        for query, expected in (
            ("水深有多少公尺", True),
            ("「水深有多少公尺」的資料", False),
            ("有幾個測站", True),
            ("有好幾個測站的資料", False),
        ):
            with self.subTest(query=query):
                self.assertEqual(expected, cues.asks_direct_value(query))
