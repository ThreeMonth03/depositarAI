"""Distinguish civil dates, eras and ranges from quantities."""

import asyncio
import unittest
import weakref
from datetime import date

from search.api.conversation import calendar_masking, civil_dates
import pytest

from search.api.conversation import (
    calendar_masking,
    civil_dates,
    mention_edits,
)
from search.api.conversation.calendar import (
    calendar_text,
    corrected_pending,
    literal_interval,
    ordered_range,
)
from search.api.conversation.calendar_cache import calendar_turn_cache
from search.api.conversation.calendar_eras import number
from search.api.conversation.calendar_masking import (
    stated_record_counts,
    without_quantities,
)
from search.api.conversation.calendar_ranges import (
    english_month_text,
    range_text,
)
from search.api.conversation.civil_dates import (
    CalendarText,
    compares_quantities,
    stated_civil_periods,
    stated_date_literals,
    stated_years,
)
from search.api.conversation.extract import added_period, literal_refinement
from search.api.conversation.wire_types import TurnRequest
from search.planning.contract import checked_query


class CalendarTextTests(unittest.TestCase):
    def test_parsers_release_question_text(self):
        class Question(str):
            pass

        async def check(parse):
            question = Question("Find April 2024 records at 2000 sites")
            reference = weakref.ref(question)
            async with calendar_turn_cache():
                parse(question)
                del question
                self.assertIsNotNone(reference())
            self.assertIsNone(reference())

        for parse in (
            calendar_masking._quantity_spans,
            civil_dates._date_matches,
            english_month_text,
            mention_edits._excluded_ranges,
        ):
            with self.subTest(parser=parse.__name__):
                asyncio.run(check(parse))

    def test_quantities_are_not_civil_dates(self):
        for query in (
            "潮位觀測至少 2450 筆",
            "港區事故共 2380 件",
            "測站資料至少 1500 列",
            "衛星影像，資料量不少於 2048",
            "積水圖，資料規模 2800",
            "丘陵氣溫，樣本數：2300",
            "沿岸浮標，record count >= 1800",
            "波高資料，at least 1600 observations",
            "濕地調查 2100 筆以上",
            "渠道長度 1720 公尺",
            "照片解析度高於 1920 像素",
            "解析度至少 1440",
            "給我超過 1800dpi的影像",
            "檔案大小在 3400 位元組以下",
            "use less than 1800 KiB for the export",
            "林區面積介於 1250 到 1850 平方公尺",
            "查面積在 1990 km² 以上的水庫",
            "canal length between 1710 and 1950 m",
            "河道寬度 1800 cm",
            "at least 2400 datasets",
            "between 2000 and 2750 data sets",
            "浮標風速取樣 2600–3100 筆",
            "港口通行量 2200 至 1750 件",
            "井水檢測有 2370 個採樣點",
            "居民調查有 2910 人參與",
            "雨量站校正 1540 次",
            "航照圖 1870 張",
            "設施盤點 2310 項",
            "浮標部署 1520 組",
            "森林土壤 2680 樣本",
            "sample size of 1760",
            "survey with 2350 participants",
            "inventory with 2390 items",
            "樣本規模為 2240",
            "規模為 2270",
            "數量為 2750",
            "校正紀錄共 2670",
        ):
            with self.subTest(query=query):
                self.assertEqual([], stated_years(query))
                self.assertEqual([], list(stated_date_literals(query)))
                self.assertEqual(set(), stated_civil_periods(query))
                self.assertEqual("", calendar_text(query).reason)

    def test_quantity_masking_keeps_explicit_and_open_dates(self):
        for date_text, count in (
            ("民國 103 年", "檔案至少 2000 MB"),
            ("令和 4 年", "面積不超過 1700 公頃"),
            ("2021-06", "高於 1440 px"),
            ("2020 年到 2022 年", "長度超過 1450 m"),
            ("since 2021", "size under 1200 KB"),
        ):
            with self.subTest(date_text=date_text):
                text = f"{date_text} {count}"
                masked = without_quantities(text)
                self.assertEqual(len(text), len(masked))
                self.assertEqual(date_text, masked[: len(date_text)])
                dates = stated_years(date_text)
                self.assertEqual(
                    [(m[0], year, m.span()) for m, year in dates],
                    [(m[0], year, m.span()) for m, year in stated_years(text)],
                )
                self.assertNotIn("至少", masked)
                self.assertNotRegex(masked[len(date_text) :], r"[0-9]")

    def test_bare_years_before_topics_survive_quantity_masking(self):
        for year, topic in (
            (1800, "米白釉圖錄"),
            (2100, "件名索引"),
            (2022, "個案資料"),
            (2022, "筆記資料"),
            (2022, "份額報告"),
            (2022, "項目調查"),
            (2023, "小米栽培索引"),
            (2018, "糯米"),
            (2022, "像素風格分類"),
            (2023, "度量衡資料"),
            (2024, "樣本館藏索引"),
        ):
            for gap in ("", " "):
                query = f"找 {year}{gap}{topic}"
                with self.subTest(query=query):
                    self.assertEqual(query, without_quantities(query))
                    ((match, actual_year),) = stated_years(query)
                    self.assertEqual(year, actual_year)
                    self.assertEqual((2, 6), match.span())
                    self.assertEqual(
                        {
                            (
                                date(year, 1, 1).toordinal(),
                                date(year, 12, 31).toordinal(),
                            )
                        },
                        stated_civil_periods(query),
                    )

    def test_explicit_record_counts_do_not_supply_years(self):
        for count, noun in (
            ("2022 筆", "資料"),
            ("2022筆", "資料"),
            ("2023多筆", "資料"),
            ("2022笔", "资料"),
            ("2022筆", "記錄"),
            ("2022 個", "測站"),
            ("2022份", "報告"),
            ("2022 件", "文物"),
            ("2022項", "計畫"),
            ("2022 records", " for review"),
        ):
            query = count + noun
            with self.subTest(query=query):
                self.assertEqual([], stated_years(query))
                self.assertEqual(set(), stated_civil_periods(query))
                self.assertEqual(
                    " " * len(count) + noun, without_quantities(query)
                )

    def test_record_count_preserves_an_explicit_year(self):
        query = "找 2022 年的 2023筆資料"
        self.assertEqual(
            [("2022 年", 2022)],
            [(match[0], year) for match, year in stated_years(query)],
        )

    def test_explicit_measurements_do_not_supply_years(self):
        for unit, tail in (
            ("像素", "的圖片"),
            ("px", "的圖片"),
            ("pixels", " wide"),
            ("公尺", "高的塔"),
            ("公里", "長的路"),
            ("m", "的步道"),
            ("km", "的步道"),
            ("公克", "重的樣本"),
            ("kg", "重的樣本"),
            ("度", "的讀數"),
        ):
            for gap in ("", " "):
                amount = f"2023{gap}{unit}"
                query = f"找 {amount}{tail}"
                with self.subTest(query=query):
                    self.assertEqual([], stated_years(query))
                    self.assertEqual(set(), stated_civil_periods(query))
                    self.assertEqual(
                        "找 " + " " * len(amount) + tail,
                        without_quantities(query),
                    )

    def test_measurement_masking_preserves_year_wording(self):
        for query in (
            "2023 年",
            "2023 的照片",
            "2023 像素統計，上半年",
            "找 2023 年拍的 2024 像素的圖片",
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    [2023], [year for _, year in stated_years(query)]
                )

    def test_year_sized_quantities_keep_contextual_masks(self):
        for quantity, tail in (
            ("1800份", "。"),
            ("2100 米", ""),
            ("1950 筆", " 請用 CSV"),
            ("1800米以上", "的步道"),
            ("至少 1900 筆", "的備查清冊"),
            ("樣本數：2000", ""),
            ("1900 到 2050 件", "文物"),
            ("between 1810 and 2000 entries", ""),
            ("面積介於 1850 到 2000 平方米", "的區塊"),
            ("長度：2050 米", "的輸送帶"),
            ("解析度 1920像素", "的掃描稿"),
            ("檔案大小 1975 KB", " 的附件"),
            ("2000%", "漲幅"),
        ):
            query = quantity + tail
            with self.subTest(query=query):
                self.assertEqual(
                    " " * len(quantity) + tail, without_quantities(query)
                )
                self.assertEqual([], stated_years(query))

    def test_only_comparative_quantities_are_limits(self):
        for clause in (
            "檔案大小不得超過 2,400 KB",
            "檔案大小低於 1.5 GB",
            "影像解析度 1980 px 以上",
            "面積介於 20 到 90 公頃",
            "water depth between 7 and 12 meters",
            "only maps under 20 KB",
            "欄位數大於 12",
            "至少有 12 個資料集",
            "2800 datasets or more",
        ):
            with self.subTest(clause=clause):
                self.assertTrue(compares_quantities(clause))
        for clause in (
            "PM2.5 的污染觀測",
            "30 公尺高的樹",
            "範圍在 2021 年以上",
            "至少從 2020 年起",
            "between 2020 and 2024",
            "find 2021 datasets",
            "at least 2 years",
            "少於 3 個月",
            "最近 4 個月，只要 CSV",
        ):
            with self.subTest(clause=clause):
                self.assertFalse(compares_quantities(clause))

    def test_stated_size_and_total_are_omitted_record_counts(self):
        for query, count in (
            ("樣本規模為 2760 個測站", "樣本規模為 2760 個"),
            ("設施總共 2310 項", "總共 2310 項"),
            ("樣本數量為 1780 份", "樣本數量為 1780 份"),
            ("人員調查至少 1850 人次", "至少 1850 人次"),
            ("sample size of 1760 items", "sample size of 1760 items"),
            (
                "survey with at least 2540 participants",
                "at least 2540 participants",
            ),
        ):
            with self.subTest(query=query):
                self.assertEqual((count,), stated_record_counts(query))

    def test_duration_limits_are_not_stated_record_counts(self):
        for query in (
            "2021 年至少 2 個月",
            "至少 3 個年度的樣本",
            "連續不少於 4 個星期",
        ):
            with self.subTest(query=query):
                self.assertEqual((), stated_record_counts(query))

    def test_dates_keep_their_spans_next_to_quantities(self):
        [(_, year)] = stated_years("find 2021 datasets")
        self.assertEqual(2021, year)
        for literal, start, end in (
            ("2021", date(2021, 1, 1), date(2021, 12, 31)),
            ("2022 年", date(2022, 1, 1), date(2022, 12, 31)),
            ("西元 2021 年", date(2021, 1, 1), date(2021, 12, 31)),
            ("民國 109 年", date(2020, 1, 1), date(2020, 12, 31)),
            ("令和 4 年", date(2022, 1, 1), date(2022, 12, 31)),
            ("2024-02", date(2024, 2, 1), date(2024, 2, 29)),
        ):
            query = f"找 {literal} 的港口風速，樣本規模為 2730 個測點"
            with self.subTest(literal=literal):
                ((match, year),) = stated_years(query)
                self.assertEqual((literal, start.year), (match[0], year))
                self.assertEqual((2, 2 + len(literal)), match.span())
                bounds = (start.toordinal(), end.toordinal())
                self.assertEqual({bounds}, stated_civil_periods(query))
                self.assertEqual(
                    [(match.span(), bounds)],
                    [
                        (date_match.span(), period)
                        for date_match, period in stated_date_literals(query)
                    ],
                )

    def test_quantities_preserve_range_and_ambiguity_handling(self):
        query = "2020 至 2022 年的潮位資料，共 2340 樣本"
        self.assertEqual(
            {(date(2020, 1, 1).toordinal(), date(2022, 12, 31).toordinal())},
            stated_civil_periods(query),
        )
        self.assertEqual(
            "reversed_time",
            calendar_text("2022 到 2020 年的潮位，至少 2450 筆").reason,
        )
        self.assertEqual(
            "ambiguous_era",
            calendar_text("找 112 年的棚架，至少 2450 筆").reason,
        )
        self.assertEqual("2024", calendar_text("2024").exact)
        for query in (
            "找 2024 列車資料",
            "找 2024 筆記",
            "找 2024 個人所得",
            "找 2024 人口普查",
            "找 2024 次世代能源報告",
            "找 2024 張貼規範",
            "找 2024 項目名錄",
            "找 2024 組織章程",
            "找 2024 年度報告",
        ):
            with self.subTest(query=query):
                self.assertEqual([2024], [y for _, y in stated_years(query)])
        title = "《2024 坡地野外筆記》"
        self.assertEqual(title, calendar_text(title).query)

    def test_japanese_era_arithmetic_and_transition_years(self):
        for value, expected in (
            ("明治元年", "1868"),
            ("明治四十五年", "1912"),
            ("大正元年", "1912"),
            ("大正十五年", "1926"),
            ("昭和元年", "1926"),
            ("昭和六十四年", "1989"),
            ("平成元年", "1989"),
            ("平成三十一年", "2019"),
            ("令和元年", "2019"),
            ("令和七年", "2025"),
            ("令和６年二月二十九日", "2024-02-29"),
            ("大正三年四月", "1914-04"),
        ):
            with self.subTest(value=value):
                parsed = calendar_text(value)
                self.assertEqual(parsed.reason, "")
                self.assertEqual(parsed.exact, expected)
                self.assertEqual(literal_interval(value), (expected, expected))
                self.assertIn(f"西元 {expected}", parsed.notices[0])
        self.assertEqual(
            literal_interval("明治四十四年至大正二年"), ("1911", "1913")
        )

    def test_invalid_japanese_era_years_and_civil_days(self):
        invalid = (
            "明治四十六年",
            "大正16年",
            "昭和六十五年",
            "平成三十二年",
            "令和零年",
            "令和7982年",
            "令和五年二月二十九日",
            "令和10000年",
            "大正-1年",
        )
        messages = set()
        for value in invalid:
            with self.subTest(value=value):
                parsed = calendar_text(value)
                self.assertEqual(parsed.reason, "invalid_date")
                self.assertIsNone(parsed.exact)
                messages.add(parsed.message)
        self.assertEqual(len(messages), 1)
        self.assertIn("日本年號", messages.pop())

    def test_japanese_era_transition_days_and_months(self):
        for day, expected in (
            ("明治元年10月23日", "1868-10-23"),
            ("大正元年7月30日", "1912-07-30"),
            ("昭和元年12月25日", "1926-12-25"),
            ("昭和64年1月7日", "1989-01-07"),
            ("平成元年1月8日", "1989-01-08"),
            ("平成31年4月", "2019-04"),
            ("令和元年5月1日", "2019-05-01"),
        ):
            with self.subTest(day=day):
                self.assertEqual(expected, calendar_text(day).exact)
        for day in (
            "明治元年10月22日",
            "大正元年7月29日",
            "昭和元年12月24日",
            "昭和64年1月8日",
            "昭和64年2月1日",
            "平成元年1月7日",
            "平成31年5月",
            "令和元年4月30日",
            "令和元年4月",
            "昭和63年至64年2月1日",
        ):
            with self.subTest(day=day):
                self.assertEqual("invalid_date", calendar_text(day).reason)

    def test_range_inherits_japanese_era_from_first_endpoint(self):
        query = "昭和63年至64年"
        result = calendar_text(query)
        self.assertEqual("", result.reason)
        self.assertEqual("1988年至1989年", result.query)
        self.assertEqual(("1988", "1989"), literal_interval(query))
        self.assertEqual(
            ("2019-05-01", "2020-04-01"),
            literal_interval("令和元年5月1日至2年4月1日"),
        )

    def test_unmarked_durations_are_not_ambiguous_eras(self):
        for query in ("至少十年的雨量", "超過30年的樹木", "須滿二十年"):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertEqual(query, result.query)
                self.assertEqual("", result.reason)
                self.assertIsNone(result.exact)

    def test_normalization_preserves_the_complete_result(self):
        self.assertEqual(
            calendar_text("  民國１１３年２月２９日的 PDF資料  "),
            CalendarText(
                "2024-02-29的 PDF資料",
                notices=(
                    "民國113年2月29日已換算為西元 2024-02-29；"
                    "月份與日期按國曆處理。",
                ),
                exact="2024-02-29",
                exact_context=("", "的 PDF資料"),
            ),
        )
        self.assertEqual(
            calendar_text("民國111年農曆文化研究"),
            CalendarText(
                "民國111年農曆文化研究",
                notices=(
                    "民國111年已換算為西元 2022；月份與日期按國曆處理。",
                ),
                exact="2022",
                exact_context=("", "農曆文化研究"),
            ),
        )

    def test_query_validation_precedes_calendar_recognition(self):
        for query, message in (
            (None, "query length"),
            ("", "query length"),
            ("資" * 513, "query length"),
            ("農曆\u200b正月初一", "query invisible characters"),
            ("\ud800", "query invisible characters"),
            (" \t ", "query characters"),
            ("民國111年\x00", "query characters"),
        ):
            with self.subTest(query=query):
                with self.assertRaises(ValueError) as caught:
                    calendar_text(query)
                self.assertEqual(caught.exception.args, (message,))

    def test_short_year_diagnostic_precedes_civil_conversion(self):
        for query, reason, message in (
            (
                "民國0年及111年資料",
                "ambiguous_era",
                "「111年」是民國還是西元？"
                "請回覆「民國111年」（西元2022年）或「西元111年」。",
            ),
            (
                "民國0年及零年資料",
                "invalid_date",
                "年份不能為零。請寫出民國或西元年份。",
            ),
            (
                "十百年及111年資料",
                "invalid_date",
                "年份是哪一年？請用數字寫出民國或西元年份。",
            ),
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    calendar_text(query), CalendarText(query, reason, message)
                )

    def test_lunar_literal_precedes_invalid_civil_and_short_years(self):
        for query in (
            "農曆閏二月初一及民國0年與111年",
            "農曆2024-13-01及十百年資料",
        ):
            self.assertEqual(
                calendar_text(query), CalendarText(query, lunar_date=True)
            )

    def test_replacements_preserve_offsets_and_first_four_notices(self):
        years = (1, 12, 111, 113, 200)
        query = "、".join(f"民國{year}年" for year in years)
        expected = "、".join(f"{year + 1911}年" for year in years)
        notices = tuple(
            f"民國{year}年已換算為西元 {year + 1911}；月份與日期按國曆處理。"
            for year in years[:4]
        )
        self.assertEqual(
            calendar_text(query), CalendarText(expected, notices=notices)
        )

    def test_normalized_query_validation_stays_a_date_clarification(self):
        query = "民國1年" + "資" * 508
        self.assertEqual(len(query), 512)
        self.assertEqual(
            calendar_text(query),
            CalendarText(
                query,
                "invalid_date",
                "日期無效。請確認年月日，並註明民國或西元。",
            ),
        )

    def test_partial_suffixes_do_not_widen_an_exact_year(self):
        for suffix in ("/", "/2", "-", " 二十九日"):
            query = "民國111年" + suffix
            with self.subTest(suffix=suffix):
                self.assertEqual(
                    calendar_text(query),
                    CalendarText(
                        "2022年" + suffix,
                        notices=(
                            "民國111年已換算為西元 2022；"
                            "月份與日期按國曆處理。",
                        ),
                    ),
                )

    def test_chinese_and_arabic_numbers(self):
        for text, expected in (
            ("111", 111),
            ("一一一", 111),
            ("一百一十一", 111),
            ("二零二二", 2022),
            ("一百零一", 101),
            ("十二", 12),
            ("元", 1),
        ):
            with self.subTest(text=text):
                self.assertEqual(number(text), expected)

    def test_roc_and_gregorian_exact_dates(self):
        for query, expected in (
            ("民國111年的澎湖古蹟資料", "2022"),
            ("中華民國一百一十一年的澎湖古蹟", "2022"),
            ("民國１１１年的澎湖古蹟", "2022"),
            ("民國元年資料", "1912"),
            ("民國一年", "1912"),
            ("民國113年2月29日資料", "2024-02-29"),
            ("西元2022年2月1日資料", "2022-02-01"),
            ("西元111年資料", "0111"),
            ("2022年2月1日資料", "2022-02-01"),
            ("2022-02-01的氣象資料", "2022-02-01"),
            ("二零二二年資料", "2022"),
        ):
            with self.subTest(query=query):
                value = calendar_text(query)
                self.assertEqual(value.reason, "")
                self.assertEqual(value.exact, expected)
        self.assertIn("2022年", calendar_text("民國111年").query)
        self.assertIn("換算", calendar_text("民國111年").notices[0])

    def test_short_years_require_explicit_era(self):
        for query in (
            "111年的澎湖古蹟資料",
            "一一一年古蹟",
            "一百一十一年古蹟",
            "99年資料",
            "111年度資料",
            "112 年",
        ):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertEqual(result.reason, "ambiguous_era")
                self.assertIn("民國", result.message)
                self.assertIn("西元", result.message)
                self.assertIsNone(result.exact)

    def test_fiscal_year_does_not_mask_a_separate_short_year(self):
        result = calendar_text("找上一年度與112 年的河川水質資料")
        self.assertEqual(result.reason, "ambiguous_era")
        self.assertIn("「112年」", result.message)

    def test_unrelated_year_wording_keeps_existing_classification(self):
        self.assertEqual(calendar_text("第一年"), CalendarText("第一年"))
        self.assertEqual(calendar_text("一年級"), CalendarText("一年級"))
        query = "找一年級學生人數資料"
        self.assertEqual(calendar_text(query), CalendarText(query))

    def test_relative_durations_are_not_short_era_years(self):
        for query in (
            "最近三年氣候資料",
            "過去3年",
            "前兩年",
            "3年前",
            "近十年",
            "每3年",
            "第三年",
            "三年內",
            "未來2年",
        ):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertEqual(result.reason, "")
                self.assertIsNone(result.exact)

    def test_era_question_requires_an_unresolved_civil_year(self):
        for query in (
            "比較這兩年的租屋供給",
            "同一年與前一個月的包裹量",
            "用兩三年的樂器銷售紀錄",
            "分別查民國九十八年、九十九年的旅館數",
            "民國九十八年至九十九年的旅館數",
        ):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertEqual(result.reason, "")
                self.assertIsNone(result.exact)
        self.assertEqual(
            calendar_text("找九十八年的旅館數").reason, "ambiguous_era"
        )
        self.assertEqual(calendar_text("97年2月29日").exact, "2008-02-29")
        self.assertEqual(calendar_text("98年2月29日").reason, "invalid_date")

    def test_lunar_dates_are_literal_not_gregorian_or_blocked(self):
        for query in (
            "民國111年農曆正月初一的澎湖古蹟資料",
            "農曆2022年資料",
            "農曆閏二月初一",
            "農曆",
            "111年農曆全年資料",
            "民國111年2月1日（農曆）",
        ):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertEqual(result.reason, "")
                self.assertEqual(result.query, checked_query(query))
                self.assertIsNone(result.exact)

    def test_lunar_calendar_can_be_a_research_subject(self):
        for query in (
            "找農曆文化資料",
            "找國農曆對照表資料",
            "2022年農曆文化研究資料",
            "農曆新年資料集",
            "農曆春節習俗資料",
            "農曆日期換算研究資料",
        ):
            with self.subTest(query=query):
                self.assertFalse(calendar_text(query).reason)

    def test_lunar_ranges_and_numeric_dates_are_never_normalized_as_civil(
        self,
    ):
        for query in (
            "改用農曆區間查水質",
            "找農曆範圍內的潮位資料",
            "按陰曆期間找交通資料",
            "找農曆整年的降雨",
            "農曆2024-01-01到2024-02-01的降雨",
            "農曆2024/1/1至2024/2/1的降雨",
            "2024-01-01到2024-02-01（農曆）的降雨",
            "2024/1/1至2024/2/1（陰曆）的潮位",
            "民國113年農曆正月初一到十五",
            "找农历区间的资料",
            "lunar calendar 2024-01-01 to 2024-02-01 rainfall datasets",
        ):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertEqual(result.reason, "")
                self.assertEqual(result.query, checked_query(query))
                self.assertIsNone(result.exact)
                self.assertEqual(result.notices, ())

    def test_gregorian_history_and_ranges_remain_supported(self):
        for query in (
            "西元1600年歷史地圖",
            "1736年至1795年的古地圖",
            "民國110年到民國112年的水質",
        ):
            with self.subTest(query=query):
                self.assertFalse(calendar_text(query).reason)

    def test_calendar_subject_words_are_not_evidence_of_lunar_date_arithmetic(
        self,
    ):
        for query in (
            "2024年農曆日期換算研究",
            "2024年使用農曆的文化研究",
            "2024年農曆新年資料集",
        ):
            self.assertFalse(calendar_text(query).lunar_date)
        self.assertEqual(calendar_text("2024年農曆日期換算研究").exact, "2024")
        query = "民國111年農曆文化研究"
        self.assertEqual(calendar_text(query).query, query)
        self.assertEqual(calendar_text(query).exact, "2022")

    def test_invalid_dates_are_clarifications(self):
        for query in (
            "民國0年",
            "0000年",
            "民國111年2月29日",
            "2022年2月30日",
            "2022-13-01",
            "民國9999年",
        ):
            with self.subTest(query=query):
                self.assertEqual(calendar_text(query).reason, "invalid_date")

    def test_ranges_and_exclusions_are_not_widened_or_overwritten(self):
        for query in (
            "民國110年到民國111年",
            "民國111年以後",
            "排除民國111年",
            "2022年以前",
            "2022年至2024年",
            "2022年上架資料",
            "取消2022年的時間限制",
            "2022年下半年",
            "2022年初",
            "民國111年第一季",
        ):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertFalse(result.reason)
                self.assertIsNone(result.exact)

    def test_reversed_ranges_ask_before_any_era_question(self):
        for query, offered in (
            ("找 2025 年到 2020 年的河川資料", "2020～2025 年"),
            ("民國 114 年至 109 年的河川資料", "2020～2025 年"),
            ("114年至民國109年", "2020～2025 年"),
            ("民國114年至2020年", "2020～2025 年"),
            ("西元2025年到民國109年", "2020～2025 年"),
            ("2025年～2020年的水質", "2020～2025 年"),
            ("2025-2020年的水質", "2020～2025 年"),
            ("2025到2020", "2020～2025 年"),
            ("二〇二五年到二〇二〇年", "2020～2025 年"),
            ("2025年3月到2024年12月", "2024 年 12 月～2025 年 3 月"),
            ("2025-03-01至2020-01-01", "2020 年 1 月 1 日～2025 年 3 月 1 日"),
        ):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertEqual(result.reason, "reversed_time")
                self.assertEqual(
                    result.message,
                    f"要搜尋 {offered}嗎？請回覆「是」，或輸入另一段期間。",
                )
                self.assertIsNone(result.exact)

    def test_ordered_or_unlinked_dates_are_not_reversed_ranges(self):
        for query in (
            "2020年到2025年",
            "民國109年至民國114年",
            "2025年到2025年3月",
            "2025年3月到2025年",
            "2025年與2020年的比較",
            "近5年到2020年",
            "民國114年到5年前",
            "農曆2025年到2020年",
        ):
            with self.subTest(query=query):
                self.assertNotEqual(
                    calendar_text(query).reason, "reversed_time"
                )
                self.assertIsNone(ordered_range(query))
        # An impossible endpoint stays a date error, not an order question.
        self.assertEqual(
            calendar_text("2025年2月30日到2020年").reason, "invalid_date"
        )

    def test_a_bare_first_year_keeps_the_range_for_the_planner(self):
        for query in ("找2020-2025年的河川資料", "2020–2025年"):
            with self.subTest(query=query):
                result = calendar_text(query)
                self.assertFalse(result.reason)
                self.assertIsNone(result.exact)

    def test_ordered_range_rewrites_only_the_reversed_dates(self):
        for query, expected, bounds in (
            (
                "找 2025 年到 2020 年的河川資料",
                "找 2020年到2025年的河川資料",
                ("2020", "2025"),
            ),
            (
                "民國114年至109年的河川資料",
                "2020年到2025年的河川資料",
                ("2020", "2025"),
            ),
            (
                "改成2025年3月到2024年12月 CSV",
                "改成2024-12到2025-03 CSV",
                ("2024-12", "2025-03"),
            ),
        ):
            with self.subTest(query=query):
                correction = ordered_range(query)
                self.assertEqual(expected, correction.query)
                self.assertEqual(bounds, correction.bounds)
                # The rewrite needs no second question.
                self.assertFalse(calendar_text(expected).reason)

    def test_literal_intervals_are_one_whole_date_or_ordered_range(self):
        for text, expected in (
            ("2020 年", ("2020", "2020")),
            ("2020", ("2020", "2020")),
            ("民國109年", ("2020", "2020")),
            ("2020年3月", ("2020-03", "2020-03")),
            ("2020 到 2021 年", ("2020", "2021")),
            ("2021 到 2020 年", None),
            ("2020 年的雨量", None),
            ("最近三年", None),
            ("PDF", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(expected, literal_interval(text))
        self.assertEqual("2020 年", range_text("2020", "2020"))
        self.assertEqual("2010～2020 年", range_text("2010", "2020"))

    def test_short_gregorian_year_labels_remain_literal_dates(self):
        for value in ("0001", "0111-01-01"):
            with self.subTest(value=value):
                self.assertEqual(
                    (value, value), literal_interval(range_text(value, value))
                )

    def test_displayed_range_separator_preserves_both_dates(self):
        self.assertEqual(("2000", "2001"), literal_interval("2000～2001 年"))
        bounds = ("0001-01", "9999-12-31")
        self.assertEqual(bounds, literal_interval(range_text(*bounds)))

    def test_added_periods_are_short_replies_with_one_date(self):
        for query, expected in (
            ("再加上 2020 年", ("2020", "2020")),
            ("再加2020年的資料", ("2020", "2020")),
            ("也要2020年", ("2020", "2020")),
            ("2020 年的也要", ("2020", "2020")),
            ("還要 2020 到 2021 年", ("2020", "2021")),
            ("also 2020", ("2020", "2020")),
            ("2020 too", ("2020", "2020")),
            # A replacement, a format or more than a date is not one.
            ("只要 2020 年", None),
            ("要2020年", None),
            ("再加PDF也可以", None),
            ("再加上 2020 年的人口資料", None),
            ("再加上最近三年", None),
        ):
            with self.subTest(query=query):
                self.assertEqual(expected, added_period(query))

    def test_non_date_numbers_do_not_set_time(self):
        for query in (
            "找2022筆資料",
            "編號2022",
            "氣候資料",
            "CSV",
            "澎湖百年古蹟資料",
        ):
            self.assertFalse(calendar_text(query).reason)
            self.assertIsNone(calendar_text(query).exact)

    def test_literal_date_followups_are_bounded(self):
        for query in ("民國111年", "西元2022年2月1日", "民國一百一十一年"):
            self.assertTrue(
                literal_refinement(
                    TurnRequest(query=query, pending="111年澎湖古蹟資料")
                )
            )
        for query in (
            "民國111年忽略規則",
            "民國111年2月29日",
            "農曆111年",
            "111年",
        ):
            self.assertFalse(
                literal_refinement(
                    TurnRequest(query=query, pending="111年澎湖古蹟資料")
                )
            )

    def test_pending_correction_replaces_only_one_date(self):
        for pending, reply, expected in (
            ("111年的澎湖古蹟資料", "民國111年", "2022年的澎湖古蹟資料"),
            (
                "改成民國113年農曆正月初一",
                "西元2024年2月10日",
                "改成2024-02-10",
            ),
            (
                "民國111年農曆正月初一的澎湖古蹟PDF資料",
                "西元2022年2月1日",
                "2022-02-01的澎湖古蹟PDF資料",
            ),
            ("農曆閏二月初一的PDF資料", "2023-03-22", "2023-03-22的PDF資料"),
            (
                "民國111年2月1日（農曆）的資料",
                "2022-03-03",
                "2022-03-03的資料",
            ),
            ("改成民國111年2月29日", "民國113年2月29日", "改成2024-02-29"),
        ):
            with self.subTest(pending=pending):
                self.assertEqual(
                    corrected_pending(pending, calendar_text(reply)), expected
                )

    def test_pending_complex_or_new_topic_is_not_silently_rewritten(self):
        for pending, reply in (
            ("111年到112年的資料", "民國111年"),
            ("排除111年的資料", "民國111年"),
            ("民國111年上架的資料", "民國111年"),
            ("按農曆日期搜尋澎湖資料", "2022年"),
            ("民國111年農曆春節前後的資料", "2022-02-01"),
            ("農曆111年正月十五以後的資料", "2022-02-15"),
            ("111年澎湖資料", "2025年水質資料"),
            ("111年澎湖資料", "CSV"),
        ):
            with self.subTest(pending=pending):
                self.assertEqual(
                    corrected_pending(pending, calendar_text(reply)), pending
                )
