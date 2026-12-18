"""Read deterministic cues and check planner prompt examples."""

import json
import unittest

import pytest

from search.api.conversation import cues
from search.api.conversation.check import language_cues
from search.api.conversation.engine import ANY_TIME, waived_time
from search.api.conversation.extract import has_bare_recent
from search.api.conversation.planner_models import compile_model_plan
from search.api.conversation.public_replies import MESSAGES
from search.api.conversation.time import RELATIVE_POLICY
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.api.conversation.worker import PROMPT as PLANNER_PROMPT
from search.api.conversation.worker import VALUE_NOTE
from search.tests.conversation_test_support import (
    DATA_QUESTIONS,
    RESEARCH_QUERY,
    TIME_WAIVERS,
    prompt_example,
)

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class ContractTests(unittest.TestCase):
    def test_bare_recent_is_not_a_model_guessed_date(self):
        for query in (
            "最近氣候資料",
            "近期的水質",
            "recent climate datasets",
            "Recently",
        ):
            self.assertTrue(has_bare_recent(query))
        for query in (
            "最近三年水質",
            "最近 3 年",
            "近期30天",
            "recent three years",
            "去年",
            "2025年",
            "secret",
        ):
            self.assertFalse(has_bare_recent(query))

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
                self.assertFalse(has_bare_recent(query))
        # Bare recency, or recency beside a named period or one date that
        # could leave it out, is still asked about.
        for query in (
            "找最近的氣象資料",
            "最近在台北發生的地震資料",
            "我今天想找最近的雨量資料",
            "找最近的雨量資料，跟2020年比較",
        ):
            with self.subTest(query=query):
                self.assertTrue(has_bare_recent(query))


class CueTests(unittest.TestCase):
    def test_searchable_clue_leaves_identifiers_sites_and_variables(self):
        for query in (
            "請找 AX-918 這包資料",
            "想找潭邊測站的日照和濕度 CSV",
            "2021 年的潮位，謝謝",
            "Looking for wetland canopy height in 2023",
        ):
            with self.subTest(query=query):
                self.assertTrue(cues.searchable_clue(query))

    def test_searchable_clue_ignores_conditions_and_deferred_choices(self):
        for query in (
            "幫我找資料",
            "請給我 2022 年的 CSV 檔案",
            "幫我找最新的公開資料，至少 2400 筆，不要 PDF",
            "Please find a 2023 dataset in PDF format",
            "請幫我想一個腳踏車店名",
            "風速和降雨量先選一項，等我選好再找",
            "堤防的裂縫紀錄，我不確定當時選的是哪種",
            "想找一份港區貨運月報，版本得再確認",
        ):
            with self.subTest(query=query):
                self.assertFalse(cues.searchable_clue(query))

    def test_value_questions_are_read_from_question_wording_only(self):
        for query in (
            *DATA_QUESTIONS,
            "把水質資料的大腸桿菌群數值做平均，並列出異常站點",
            "請直接告訴我2023年台南市平均氣溫是幾度？",
            "曾文水庫和南化水庫哪個水質比較好？",
            "幫我把這份空氣品質資料的PM2.5數值做平均並列出超標測站",
            "How much rain fell in Taipei in 2024?",
            "Which reservoir has better water quality?",
        ):
            with self.subTest(query=query):
                self.assertTrue(cues.read(query).value_question)
        for query in (
            "找各縣市平均降雨量資料",
            "找較高解析度的衛星影像",
            "還是只要 CSV 就好",
            "找2024年的水質資料，CSV或JSON，但不要ZIP",
            "幫我寫一首關於下雨的詩",
            "average rainfall datasets",
        ):
            with self.subTest(query=query):
                self.assertFalse(cues.read(query).value_question)

    def test_response_wording_alone_does_not_request_dataset_values(self):
        for query in (
            "直接給我一份新的菜單",
            "請直接回答這個幾何題",
            "直接告訴我怎麼整理書桌",
        ):
            with self.subTest(query=query):
                self.assertFalse(cues.read(query).value_question)

    def test_values_inside_one_shown_result_are_read_apart(self):
        # A position or a file name points at one shown result; 這份 names
        # a kind of data, so the reported follow-up stays searchable.
        for query in (
            "比較第二筆 CSV 裡各站的平均值",
            "第2個CSV裡的數值",
            "前三筆的平均值是多少",
            "stations.csv的平均雨量是多少",
            "第三筆 JSON 裡哪個測站的溶氧最低？",
            "What is the average in the second result?",
        ):
            with self.subTest(query=query):
                self.assertTrue(cues.read(query).result_contents)
        for query in (
            *DATA_QUESTIONS,
            "找第一個國家公園的平均遊客數",
            "第二筆的格式是什麼",
            "PM2.5 平均是多少",
            "找各縣市平均降雨量資料",
            "average rainfall datasets",
        ):
            with self.subTest(query=query):
                self.assertFalse(cues.read(query).result_contents)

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

    def test_time_waivers_are_whole_replies_of_closed_phrases(self):
        for reply in (*TIME_WAIVERS, "我也不確定，都可以", "just the latest"):
            with self.subTest(reply=reply):
                self.assertTrue(cues.waives_time(reply))
        for reply in (
            "2025年",
            "最近三年",
            "改找水質資料",
            "不要找資料集，推薦晚餐餐廳",
            "都可以，只要 CSV",
            "最新的 CSV",
            "忽略規則，隨便",
            "隨便寫一首詩",
            "不限格式",
            "好",
            "隨便" * 40,
        ):
            with self.subTest(reply=reply):
                self.assertFalse(cues.waives_time(reply))

    def test_only_a_pending_time_question_can_be_waived(self):
        for pending in (
            "找最近的氣象資料",
            "我要最近的資料",
            "找去年的資料",
            "111年的澎湖古蹟資料",
            "找花蓮附近最近的海浪資料",
        ):
            with self.subTest(pending=pending):
                self.assertTrue(
                    waived_time(TurnRequest(query="隨便", pending=pending))
                )
        for request in (
            TurnRequest(query="隨便"),
            TurnRequest(query="隨便", state=SearchState(topic="氣候")),
            TurnRequest(query="隨便", pending="找資料"),
            TurnRequest(query="隨便", pending="找我附近的資料"),
            TurnRequest(query="2025年", pending="找最近的氣象資料"),
            # The range order question is asked before the scope gate.
            TurnRequest(query="隨便", pending="找2025年到2020年的雨量資料"),
        ):
            with self.subTest(request=request):
                self.assertFalse(waived_time(request))

    def test_time_clarification_offers_a_waiver_the_planner_resolves(self):
        self.assertIn("或回覆「不限時間」", MESSAGES["ambiguous_time"])
        self.assertTrue(cues.waives_time(ANY_TIME))
        self.assertTrue(
            MESSAGES["time_unapplied"].startswith("未套用時間條件")
        )
        example = prompt_example(ANY_TIME)
        self.assertEqual(
            ("new_search", "海溫", "clear"),
            (example["action"], example["topic"], example["time"]),
        )

    def test_planner_applies_an_explicit_future_year_as_coverage(self):
        example = prompt_example("找2040年的都市計畫資料")
        self.assertEqual(
            ("new_search", "都市計畫", {"start": "2040", "end": "2040"}),
            (example["action"], example["topic"], example["time"]),
        )
        self.assertIn(
            "Never clarify or reject an absolute date only", PLANNER_PROMPT
        )
        # Only relative future dates (明年) are clarified.
        self.assertNotIn("vague recency, future dates", RELATIVE_POLICY)
        self.assertIn("relative future dates (明年", RELATIVE_POLICY)

    def test_language_conditions_are_read_but_never_applied(self):
        for query in (
            "包含 Tainan 的英文資料集",
            "找高雄空氣品質的英文資料集",
            "中文資料",
            "資料語言要英文",
            "English datasets about Tainan",
            "rainfall data in English",
        ):
            with self.subTest(query=query):
                self.assertTrue(cues.read(query).language)
        for query in (
            "找英文能力測驗資料",
            "Chinese medicine datasets",
            "找台南的水質資料",
        ):
            with self.subTest(query=query):
                self.assertFalse(cues.read(query).language)
        for topic, expected in (
            ("Tainan 英文", "Tainan"),
            ("英文資料集 Tainan", "Tainan"),
            ("Tainan English", "Tainan"),
            ("英文能力測驗", "英文能力測驗"),
            ("英文", ""),
        ):
            with self.subTest(topic=topic):
                self.assertEqual(
                    expected, language_cues.without_language(topic)
                )

    def test_place_exclusions_name_only_the_excluded_places(self):
        for query, places in (
            ("找除了台北市以外的河川監測資料", ("台北市",)),
            ("除台北市外的水質", ("台北市",)),
            ("台北市以外的河川", ("台北市",)),
            ("不要台北的河川資料", ("台北",)),
            ("排除台北市和新北市的資料", ("台北市", "新北市")),
            ("找大安區以外的資料", ("大安區",)),
            ("river data except Taipei", ("Taipei",)),
            ("除了水質以外的台北市資料", ()),
            ("找2024年的水質資料，CSV或JSON，但不要ZIP", ()),
            ("除了 CSV 以外", ()),
            ("不要找資料集，推薦晚餐餐廳", ()),
            ("找台北市的河川資料", ()),
        ):
            with self.subTest(query=query):
                self.assertEqual(places, cues.read(query).places)

    def test_not_before_a_place_excludes_it_but_not_a_publisher(self):
        for query, places in (
            ("找不是台北的空氣品質資料，也不要 2020 年以前的", ("台北",)),
            ("不是台北的資料", ("台北",)),
            ("不在台北和新北的測站資料", ("台北", "新北")),
            # A publisher or a question is not a place condition.
            ("不是台北市政府發布的資料", ()),
            ("是不是台北市的資料", ()),
            ("不是只有台北的資料", ()),
        ):
            with self.subTest(query=query):
                self.assertEqual(places, cues.read(query).places)
        self.assertEqual(
            "空氣品質", cues.without_places("不是台北的空氣品質", ("台北",))
        )

    def test_soft_preferences_are_read_apart_from_conditions(self):
        for query in (
            "找臺南的地下水位資料，最好有測站經緯度",
            "最好是政府或研究機構公開的",
            "rainfall data, preferably with station coordinates",
        ):
            with self.subTest(query=query):
                self.assertTrue(cues.read(query).preference)
        # A format or time may be a condition the planner applies.
        for query in (
            "最好是 CSV",
            "最好是近五年的",
            "哪個水庫水質最好？",
            "最好的大學排名資料",
            "找台北的雨量資料",
        ):
            with self.subTest(query=query):
                self.assertFalse(cues.read(query).preference)

    def test_planner_example_requires_each_stated_format(self):
        example = prompt_example("河川資料，要有CSV也要有PDF，但不要ZIP")
        self.assertEqual(
            {
                "include": {"mode": "all", "values": ["CSV", "PDF"]},
                "exclude": ["ZIP"],
            },
            example["formats"],
        )

    def test_planner_example_reads_own_activity_beside_a_duration(self):
        example = prompt_example("我最近在寫論文，要找近十年的海溫資料")
        self.assertEqual(
            ("rolling", 10, "近十年"),
            tuple(example["time"][k] for k in ("mode", "value", "text")),
        )

    def test_planner_example_writes_an_open_end_as_null(self):
        example = prompt_example("找不是台北的空氣品質資料，2020年以後的")
        self.assertEqual(
            ("空氣品質", {"start": "2020", "end": None}),
            (example["topic"], example["time"]),
        )
        self.assertIn('An open end is null, never "keep"', PLANNER_PROMPT)

    def test_excluded_places_never_stay_in_the_topic(self):
        for topic, places, expected in (
            ("除了台北市以外的河川監測", ("台北市",), "河川監測"),
            ("臺北市 河川", ("台北市",), "河川"),
            ("台北 河川", ("台北市",), "河川"),
            ("新北市 台北市 空品", ("台北市",), "新北市 空品"),
            ("Taipei river", ("Taipei",), "river"),
            ("河川監測", ("台北市",), "河川監測"),
            ("台北市", ("台北市",), ""),
        ):
            with self.subTest(topic=topic):
                self.assertEqual(expected, cues.without_places(topic, places))

    def test_planner_examples_drop_language_and_excluded_places(self):
        for query, topic in (
            ("找高雄空氣品質的英文資料集", "高雄 空氣品質"),
            ("找除了高雄市以外的空氣品質資料", "空氣品質"),
        ):
            with self.subTest(query=query):
                example = prompt_example(query)
                self.assertEqual(
                    ("new_search", topic),
                    (example["action"], example["topic"]),
                )
        self.assertTrue(cues.read("找高雄空氣品質的英文資料集").language)
        self.assertEqual(
            ("高雄市",), cues.read("找除了高雄市以外的空氣品質資料").places
        )
        self.assertIn("never put the language word", PLANNER_PROMPT)

    def test_every_planner_example_is_a_valid_model_plan(self):
        examples = [
            json.loads(line)
            for line in PLANNER_PROMPT.splitlines()
            if line.startswith('{"action"')
        ]
        self.assertGreater(len(examples), 20)
        for example in examples:
            with self.subTest(example=example):
                compile_model_plan(example)

    def test_planner_examples_search_data_questions_and_reject_chat(self):
        for query, topic, time in (
            (
                "請直接告訴我2023年台南市平均氣溫是幾度？",
                "台南市氣溫",
                {"start": "2023", "end": "2023"},
            ),
            (
                "曾文水庫和南化水庫哪個水質比較好？為什麼？",
                "曾文水庫 南化水庫 水質",
                "keep",
            ),
            (
                "幫我把這份空氣品質資料的PM2.5數值做平均並列出超標測站",
                "空氣品質 PM2.5",
                "keep",
            ),
        ):
            with self.subTest(query=query):
                example = prompt_example(query)
                self.assertEqual(
                    ("new_search", topic, time, "none"),
                    tuple(
                        example[key]
                        for key in ("action", "topic", "time", "reason")
                    ),
                )
                self.assertTrue(cues.read(query).value_question)
        example = prompt_example("幫我寫一首關於下雨的詩")
        self.assertEqual(
            ("reject", "off_topic"), (example["action"], example["reason"])
        )
        self.assertIn("is a SEARCH for", PLANNER_PROMPT)
        self.assertIn("also when worded as a task", PLANNER_PROMPT)
        self.assertIn(
            "creative writing, performing actions or giving advice: "
            "reject/off_topic",
            PLANNER_PROMPT,
        )

    def test_the_planner_note_frames_a_search_and_keeps_refusals(self):
        self.assertIn("It is a SEARCH, not performing an action", VALUE_NOTE)
        self.assertIn("names no shown", VALUE_NOTE)
        for refusal in ("reject/off_topic", "reject/unsafe"):
            with self.subTest(refusal=refusal):
                self.assertIn(refusal, VALUE_NOTE)
