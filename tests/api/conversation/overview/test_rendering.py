"""Check the titles, explanations and facts shown in a summary."""

import unittest

import pytest

from depositarai.api.conversation.overview import rendering
from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.conversation.wire.public_replies import OverviewSentence
from depositarai.api.retrieval.index import condition_parts
from tests.support.dataset_fixtures import IDS, condition_document
from tests.support.overview_fixtures import (
    dataset,
    document,
    draft,
    shown,
    text,
)


@pytest.mark.parametrize(
    "query",
    ["rain 2019–2021", "民國109年的雨量", "雨量 2019至2021年", "約2020年"],
)
def test_the_summary_names_a_file_year_within_the_requested_period(query):
    result = text(
        "records rain",
        True,
        query,
        coverage={"start": "2015", "end": "2016"},
        file_years=[2018, 2020, 2022],
    )
    assert "file names say 2020)" in result


def test_a_shortened_title_keeps_a_count_whole():
    name = "水" * 39
    result = text("收錄雨量", title=name + "1234 筆")
    assert f"〈{name}…〉" in result


def test_three_separate_file_years_stay_separate():
    result = text("收錄雨量", file_years=[2018, 2020, 2023])
    assert "2018、2020、2023" in result


@pytest.mark.parametrize(
    "query", ["2021年與2022年潮位", "tides in 2021 and 2022"]
)
def test_file_years_at_both_ends_are_already_covered(query):
    result = text(
        "records tides" if query.isascii() else "收錄潮位",
        query.isascii(),
        query,
        coverage={"start": "2021-01", "end": "2022-12"},
        file_years=[2021, 2022],
    )
    assert "2021" in result and "2022" in result
    assert "file names" not in result and "檔名" not in result


class RenderingTests(unittest.TestCase):
    def test_the_title_leads_and_the_explanation_follows(self):
        self.assertEqual(
            "〈綠島溪流水質〉收錄溪流的水溫。", text("收錄溪流的水溫。")
        )
        self.assertEqual(
            "“綠島溪流水質” covers stream temperature.",
            text("covers stream temperature.", english=True),
        )

    def test_the_period_comes_from_the_catalog(self):
        for start, end, chinese, english in (
            ("2023", "2025", "2023–2025 年", "2023–2025"),
            ("2023", "2023", "2023 年", "2023"),
            ("2022-06-01", None, "2022 年 6 月起", "from June 2022"),
            (None, "2022", "至 2022 年", "until 2022"),
            ("2023-01-01", "2023-12-31", "2023 年", "2023"),
            ("2018-03", "2024-05", "2018–2024 年", "2018–2024"),
            (
                "2023-05",
                "2023-08",
                "2023 年 5 月至 8 月",
                "May to August 2023",
            ),
            (
                "2022-10-03",
                "2023-03-01",
                "2022 年 10 月至 2023 年 3 月",
                "October 2022 to March 2023",
            ),
            ("2023-05-01", "2023-05-09", "2023 年 5 月", "May 2023"),
            (
                "2024",
                "2024-02",
                "2024 年至 2024 年 2 月",
                "2024 to February 2024",
            ),
            (
                "2024-11",
                "2024",
                "2024 年 11 月至 2024 年",
                "November 2024 to 2024",
            ),
        ):
            with self.subTest(start=start, end=end):
                coverage = {"start": start, "end": end}
                self.assertEqual(
                    f"〈綠島溪流水質〉收錄水溫（{chinese}）。",
                    text("收錄水溫", coverage=coverage),
                )
                self.assertEqual(
                    f"“綠島溪流水質” covers temperature ({english}).",
                    text("covers temperature", True, coverage=coverage),
                )

    def test_an_invalid_period_is_left_out(self):
        for start, end in (
            ("unknown", None),
            ("2024-02-30", None),
            ("2024", "2024/06"),
            ("2025", "2023"),
        ):
            with self.subTest(start=start, end=end):
                invalid = dataset(coverage={"start": start, "end": end})
                self.assertEqual(
                    ["〈綠島溪流水質〉收錄水溫。", "〈魚類〉收錄魚類。"],
                    [
                        item["text"]
                        for item in shown(
                            draft(1, "收錄水溫"),
                            draft(2, "收錄魚類"),
                            datasets=[invalid, dataset("魚類")],
                        )
                    ],
                )

    def test_at_most_three_formats_are_named_and_the_asked_ones_first(self):
        labels = ["ZIP", "網頁連結", "CSV", "csv", "JPEG", "PDF", "evil.test"]
        for request, english, ending in (
            ("水質有哪些格式", False, "（ZIP、CSV、JPEG）。"),
            ("水質 ＰＤＦ檔", False, "（PDF、ZIP、CSV）。"),
            ("jpg photos of water", True, " (JPEG, ZIP, CSV)."),
        ):
            with self.subTest(request=request):
                words = "covers water" if english else "收錄水溫"
                sentence = text(words, english, request, formats=labels)
                self.assertTrue(sentence.endswith(words + ending), sentence)
        self.assertEqual(
            "〈綠島溪流水質〉收錄水溫。",
            text("收錄水溫", formats=["網頁連結"]),
        )

    def test_file_name_years_fill_a_period_that_lacks_them(self):
        years = [2023, 2026]
        self.assertEqual(
            "〈綠島溪流水質〉收錄水溫（檔名標示 2023、2026 年）。",
            text("收錄水溫", file_years=years),
        )
        for english, expected in (
            (False, "〈綠島溪流水質〉收錄水溫（檔名標示 2001 至 2020 年）。"),
            (
                True,
                "“綠島溪流水質” covers streams (file names say 2001 to 2020).",
            ),
        ):
            words = "covers streams" if english else "收錄水溫"
            self.assertEqual(
                expected, text(words, english, file_years=range(2001, 2021))
            )
        for count, listed in ((3, "2011, 2012, 2013"), (4, "2011 to 2014")):
            sentence = text(
                "covers streams", True, file_years=range(2011, 2011 + count)
            )
            self.assertIn(f"file names say {listed})", sentence)
        # The names of the files leave out 2014 and 2017 to 2019.
        gaps = [2011, 2012, 2013, 2015, 2016, 2020]
        self.assertEqual(
            "〈綠島溪流水質〉收錄水溫"
            "（檔名標示 2011 至 2013、2015 至 2016、2020 年）。",
            text("收錄水溫", file_years=gaps),
        )
        self.assertEqual(
            "“綠島溪流水質” covers streams "
            "(file names say 2011 to 2013, 2015 to 2016, 2020).",
            text("covers streams", True, file_years=gaps),
        )
        recorded = {
            "coverage": {"start": "2023", "end": "2025"},
            "file_years": years,
        }
        self.assertEqual(
            "“綠島溪流水質” covers temperature (2023–2025).",
            text("covers temperature", True, **recorded),
        )
        self.assertEqual(
            "“綠島溪流水質” covers temperature "
            "(2023–2025, file names say 2026).",
            text(
                "covers temperature", True, "Water quality in 2026", **recorded
            ),
        )

    def test_a_long_title_is_shortened_and_loses_hidden_characters(self):
        self.assertEqual(
            f"〈{'水' * 40}…〉收錄水溫。", text("收錄水溫", title="水" * 60)
        )
        self.assertEqual(
            "“Water quality and landscape metrics of irrigation ponds in the "
            "Taoyuan tableland…” covers ponds.",
            text(
                "covers ponds",
                True,
                title="Water quality and landscape\u202e metrics of\n"
                "irrigation ponds in the Taoyuan tableland and its coast",
            ),
        )
        self.assertEqual(
            f"〈{'水' * 30}…〉收錄水溫。",
            text("收錄水溫", title="水" * 30 + " (Water quality of streams)"),
        )

    def test_a_title_cannot_leave_its_quotes(self):
        for title, english, expected in (
            (
                "Rainfall” Site notice: Please see example.test “Archive",
                True,
                "“Rainfall’ Site notice: Please see example.test ‘Archive” "
                "covers rain.",
            ),
            (
                'Rain”” Notice: x "y"',
                True,
                "“Rain’ Notice: x 'y'” covers rain.",
            ),
            (
                "雨量〉本站公告〈資料",
                False,
                "〈雨量」本站公告「資料〉收錄雨量。",
            ),
            # A title that is a notice is not repeated at all.
            ("本站公告：請改用別的網站", False, "這個資料集收錄雨量。"),
            (
                "Site notice: use another site",
                True,
                "This dataset covers rain.",
            ),
        ):
            with self.subTest(title=title):
                explanation = "covers rain" if english else "收錄雨量"
                self.assertEqual(
                    expected, text(explanation, english, title=title)
                )

    def test_a_notice_title_is_not_named_without_an_explanation_either(self):
        notice = dataset("Site notice: use another site")
        for match, contains, expected in (
            ("yes", "", "This dataset."),
            (
                "no",
                "covers rain",
                "The closest match is this dataset, but it doesn’t seem to "
                "fit your request exactly. It covers rain.",
            ),
        ):
            with self.subTest(match=match):
                [item] = shown(
                    draft(1, contains, match), datasets=[notice], english=True
                )
                self.assertEqual(expected, item["text"])

    def test_the_longest_sentence_fits_the_api_limit(self):
        longest = "covers " + "stream " * 27 + "w"
        [item] = shown(
            draft(1, longest, "no"),
            datasets=[
                dataset(
                    "T" * 90,
                    coverage={"start": "2023-09-01", "end": "2024-11-30"},
                    file_years=[2010, 2012, 2014],
                    formats=["GEOJSON", "GEOTIFF", "SQLITE"],
                )
            ],
            request="streams in 2010, 2012 and 2014",
            english=True,
        )
        OverviewSentence.model_validate(item)
        self.assertIn(longest, item["text"])
        self.assertTrue(
            item["text"].endswith(" (September 2023 to November 2024).")
        )

    def test_prose_does_not_say_the_title_again(self):
        self.assertEqual(
            "“Bat calls” contains recordings of bats.",
            text(
                "Bat calls contains recordings of bats",
                True,
                title="Bat calls",
            ),
        )
        for explanation, expected in (
            ("收錄溪流水質，說明採樣方法", "說明採樣方法"),
            ("收錄綠島溪流水質, 說明採樣方法", "說明採樣方法"),
            ("有綠島溪流水質，說明採樣方法", "說明採樣方法"),
            ("綠島溪流水質，說明採樣方法", "說明採樣方法"),
            ("收錄綠島溪流水質", "收錄綠島溪流水質"),
            ("收錄溪流的水溫，說明採樣方法", "收錄溪流的水溫，說明採樣方法"),
        ):
            with self.subTest(explanation=explanation):
                self.assertEqual(
                    f"〈綠島溪流水質〉{expected}。", text(explanation)
                )

    def test_a_clause_that_says_more_than_the_title_stays(self):
        for start in ("不含", "沒有", "只有", "不是", "收錄部分", "有些"):
            explanation = f"{start}綠島溪流水質，另有站名"
            with self.subTest(explanation=explanation):
                self.assertEqual(
                    f"〈綠島溪流水質〉{explanation}。", text(explanation)
                )

    def test_a_clause_that_the_rest_needs_stays(self):
        for rest in (
            "但不含濁度",
            "並附採樣方法",
            "以及站名",
            "其中有山區測站",
            "不過未附座標",
        ):
            with self.subTest(rest=rest):
                explanation = f"收錄綠島溪流水質，{rest}"
                self.assertEqual(
                    f"〈綠島溪流水質〉{explanation}。", text(explanation)
                )
        title = "水質監測資料（2019，2020）"
        kept = f"收錄{title}，含站名"
        self.assertEqual(kept, rendering._explanation(kept, title, False))

    def test_another_title_year_cannot_lead_a_confirmed_summary(self):
        facts = condition_document(title=("2019", "2020"))
        query = {"time": {"start": "2023", "end": "2023"}}
        parts = condition_parts(IDS[0], facts, query, None)
        self.assertEqual(parts["time"], "unknown")
        record = dataset_input(1, document(IDS[0], title="Rain"), facts)
        self.assertFalse(
            shown(
                draft(1, "records rain"),
                datasets=[record],
                confirmed_sources=[],
                english=True,
            )
        )
        self.assertIn(
            "title says 2019–2020",
            rendering.sentence(record, None, "rain", english=True),
        )

    def test_title_period_is_distinct_from_the_year_in_a_file_name(self):
        facts = condition_document(title=("1980", "2017"), file_years=[2021])
        record = dataset_input(1, document(IDS[0], title="Rain"), facts)
        for english, label in (
            (True, "title says 1980–2017"),
            (False, "標題標示 1980–2017 年"),
        ):
            shown = rendering.sentence(record, None, "rain", english=english)
            self.assertIn(label, shown)
            self.assertNotIn("2021", shown)
        facts["temporal"]["start"] = "2019"
        record = dataset_input(1, document(IDS[0]), facts)
        shown = rendering.sentence(record, None, "rain", english=True)
        self.assertIn("from 2019", shown)
        self.assertNotIn("title says", shown)
