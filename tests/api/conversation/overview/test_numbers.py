"""Check what survives in the sentence, including its punctuation."""

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.conversation.overview.sentences import checked_sentences
from tests.api.conversation.test_overview import (
    ExplanationCase,
    dataset,
    shown,
    text,
)
from tests.support.overview_fixtures import conditions, document, draft


def _kept(source: str, claim: str):
    return "收錄" in text(
        f"收錄測站 {claim} 的資料", description=f"測站 {source} 的資料"
    )


@pytest.mark.parametrize(
    ("first", "second", "supported"),
    [
        ("1，5", "15", False),
        ("1,5", "15", False),
        ("1，5", "1、5", True),
        ("1,5", "1 5", True),
        ("1,500", "1500", True),
        ("1，500", "1500", True),
        ("12,345,678", "12345678", True),
        ("1,500.25", "1500.25", True),
        ("1234,567", "1234567", False),
        ("1,23,456", "123456", False),
        ("1,500,5", "15005", False),
        ("1.2,345", "1.2345", False),
        ("0,123", "0123", False),
        ("1.5", "1,5", False),
        ("1.5", "15", False),
        ("1.2.3", "123", False),
        ("0.05", "0.5", False),
        ("0.50", ".5", True),
        ("5.00", "5", True),
        ("1 5", "15", False),
        ("1/5", "15", False),
        ("1-5", "15", False),
        ("１，５", "15", False),
        ("１２", "12", True),
        ("0", "000", False),
        ("A007", "A7", False),
        ("００１", "001", True),
        ("零零七", "007", True),
        ("零零七", "7", False),
        ("2010–2015", "2010 - 2015", True),
        ("2010–2015", "2011–2015", False),
        ("1-5", "1–5", True),
        ("−5", "-5", True),
        ("-5", "5", False),
        ("負五", "-5", True),
        ("負五", "5", False),
        ("5°C", "5 °C", True),
        ("5°C", "5 km", False),
        ("5 km", "5 m", False),
        ("5公里", "5 公里", True),
        ("5", "5", True),
        ("二十五", "25", True),
        ("二〇一五", "2015", True),
        ("一百零二", "102", True),
        ("兩", "2", True),
        ("一、五", "15", False),
        ("民國112年", "2023年", True),
        ("民國一百一十二年", "2023年", True),
        ("民國112年", "112年", False),
        ("民國112年", "2024年", False),
    ],
)
def test_number_support_in_both_directions(
    first: str, second: str, supported: bool
):
    assert _kept(first, second) == supported
    assert _kept(second, first) == supported


@given(
    left=st.integers(1, 9999),
    right=st.integers(1, 99),
    separator=st.text(
        alphabet=",，、.． /／-–—−　\t\n;；:：·", min_size=1, max_size=4
    ),
)
@example(left=1, right=5, separator="，")
def test_separated_numbers_cannot_support_their_concatenation(
    left: int, right: int, separator: str
):
    # The last group is too short for thousands, even after width folding.
    assert not _kept(f"{left}{separator}{right}", f"{left}{right}")


def test_each_number_must_come_from_the_cited_record():
    record = {
        "number": 1,
        "title": "綠島溪流水質",
        "description": "測站 1，5",
        "coverage": {"start": None, "end": None},
        "file_years": [],
        "formats": [],
    }
    sentences, _ = checked_sentences(
        [{"source": 1, "contains": "收錄測站 15 的資料", "match": "yes"}],
        [record],
        "找測站 15",
        english=False,
    )
    [sentence] = sentences
    assert sentence["text"] == "〈綠島溪流水質〉。"


def test_file_years_are_evidence_but_the_source_rank_is_not():
    assert "收錄" in text("收錄2023年的資料", file_years=[2023])
    assert "收錄" not in text("收錄1號測站的資料", file_years=[2023])


def test_a_bare_number_cannot_supply_a_measurement():
    assert not _kept("5", "5公里")
    assert not _kept("2019", "2019%")
    assert not _kept("5公里", "5公里與5公尺")


def test_a_unit_cannot_come_from_the_next_field():
    result = text("收錄5公里的資料", title="測站5", description="公里數與里程")
    assert result == "〈測站5〉。"


def test_a_calendar_era_stays_with_its_own_year():
    for description, year in (("112年", "112"), ("民國 112年", "2023")):
        for claim in ("112", "2023"):
            words = f"收錄{claim}年的資料"
            result = text(words, title="民國", description=description)
            assert (words in result) == (claim == year)


def test_a_column_with_a_unit_is_still_supported():
    assert "收錄" in text("收錄距離（公里）的資料", description="距離（公里）")
    assert "收錄" in text("收錄5的資料", description="距離5公里")


def test_a_measurement_must_use_the_number_it_was_given_with():
    assert "收錄" not in text(
        "收錄5 km的資料", description="溫度5°C，距離8 km"
    )


@pytest.mark.parametrize(
    ("description", "correct", "reversed_claim"),
    [
        (
            "2020 rainfall 12 mm, 2021 rainfall 30 mm",
            "reports 2021 rainfall 30 mm, 2020 rainfall 12 mm",
            "reports 2020 rainfall 30 mm, 2021 rainfall 12 mm",
        ),
        (
            "2020年雨量12毫米，2021年雨量30毫米",
            "記錄2020年雨量12毫米，2021年雨量30毫米",
            "記錄2020年雨量30毫米，2021年雨量12毫米",
        ),
        (
            "2019年5站，2020年7站",
            "記錄2020年7站，2019年5站",
            "記錄2019年7站，2020年5站",
        ),
        (
            "Station A 12, station B 30, station C 8",
            "reports station C 8, station B 30, station A 12",
            "reports station A 30, station B 12, station C 8",
        ),
        (
            "Station A 12, station B 30",
            "reports station A 12, station B 30",
            "reports station A 30, station B 12",
        ),
        (
            "Station A 12, station B 30",
            "reports station B 30, station A 12",
            "reports station B 12, station A 30",
        ),
        (
            "Station A 12, station B 30",
            "reports 12 at station A and 30 at station B",
            "reports 30 at station A and 12 at station B",
        ),
        (
            "Station A 12, station B 30",
            "reports station A 12 and station B 30",
            "reports station A 30 station B 12",
        ),
        (
            "甲站雨量12毫米，乙站雨量30毫米",
            "記錄甲站雨量12毫米，乙站雨量30毫米",
            "記錄甲站雨量30毫米，乙站雨量12毫米",
        ),
    ],
)
def test_measurements_stay_with_their_stations(
    description: str, correct: str, reversed_claim: str
):
    def render(claim: str):
        return text(
            claim, claim.isascii(), title="Rainfall", description=description
        )

    assert correct in render(correct)
    expected = "“Rainfall”." if correct.isascii() else "〈Rainfall〉。"
    assert render(reversed_claim) == expected


@pytest.mark.parametrize(
    ("description", "claim"),
    [
        ("各校男女比例與大專學生人數", "收錄各校男女比例及大專學生人數"),
        ("比例尺1/5000的道路長度", "提供比例尺1/5000的道路長度"),
        ("Over 300 stations.", "covers more than 300 stations"),
        (
            "North 12 stations, south 30 stations",
            "reports 12 and 30 stations in the north and south",
        ),
        (
            "Rainfall was higher in 2021 than in 2020",
            "shows 2021 rainfall was higher than 2020",
        ),
    ],
)
def test_wording_can_differ_from_the_record(description: str, claim: str):
    assert claim in text(claim, claim.isascii(), description=description)


def test_only_an_unambiguous_reversal_costs_the_explanation():
    claim = "reports 2020 rainfall 30 mm, 2021 rainfall 12 mm"
    for description in (
        "2020 rainfall 12 mm, 2021 rainfall 30 mm, 2020 rainfall 30 mm",
        "2019 rainfall 12 mm, 2020 rainfall 30 mm, 2021 rainfall 8 mm",
        "2020 and 2021 rainfall readings of 12 mm and 30 mm",
    ):
        assert claim in text(claim, True, description=description)


def test_two_readings_in_one_year_leave_the_pair_ambiguous():
    for a, b in ((2020, 2021), (2021, 2020)):
        report = f"{a}年5站，{a}年8站，{b}年7站"
        words = f"記錄{a}年7站，{b}年5站，{b}年8站"
        assert words in text(words, description=report)


def test_both_station_labels_must_agree_across_files():
    files = [
        {"excerpt": "Station A 12, station B 30"},
        {"excerpt": "Station A 30, station C 12"},
    ]
    for station, kept in (("B", False), ("C", True)):
        words = f"reports station A 30, station {station} 12"
        result = text(words, True, title="Rain", resources=files)
        assert (words in result) == kept


def test_a_year_also_in_an_unseen_filename_has_no_single_source():
    record = dataset(description="2024年", file_years=[2024])
    words = "收錄 2024 年的資料"
    [item] = shown(draft(1, words), datasets=[record])
    assert words in item["text"]
    assert "field" not in item


def test_a_cut_inside_a_region_keeps_only_the_years_source():
    title = "the northern part of Taiwan"
    record = dataset(title=title, description="2019 rainfall")
    words = f"shows 2019 rainfall in {title} Oxford"
    [item] = shown(draft(1, words), datasets=[record], english=True)
    assert "in the northern part." in item["text"]
    assert item["field"] == "description"


def test_a_long_table_keeps_only_its_own_description():
    key = "00000000-0000-4000-8000-000000000001"
    file = {
        "resource_id": key,
        "name": "rain.csv",
        "format": "CSV",
        "columns": [f"欄{i}" for i in range(17)],
        "excerpt": "",
    }
    facts = conditions(None, None)
    facts["resource_descriptions"] = [
        (key, "rain.csv", "收錄 30 站"),
        ("", key, "收錄 40 站"),
    ]
    record = dataset_input(1, document("a", resource_context=[file]), facts)
    for words, source in (("收錄 30 站", key), ("收錄 40 站", None)):
        [item] = shown(draft(1, words), datasets=[record])
        assert words in item["text"] and item.get("resource_id") == source


class NumberTests(ExplanationCase):
    def test_a_number_is_shown_only_if_the_record_has_it(self):
        english = {
            "description": "Taken every 5 minutes in twelve plots. "
            "The batteries last 48 hours. 1,250 samples of 0.5 L.",
        }
        chinese = {
            "description": "每五分鐘記錄一次，共十二個樣區與兩條溪，"
            "電池可用４８小時，苗栗三義的 1,250 筆樣本，共四十種。"
        }
        for record, is_english, explanation, kept in (
            (english, True, "covers light every 5 minutes", True),
            (english, True, "covers light every five minutes", True),
            (english, True, "covers light in 12 plots", True),
            (english, True, "covers runs of 48 hours", True),
            (english, True, "covers runs of 48-hour length", True),
            (english, True, "covers 1250 water samples", True),
            (english, True, "covers 0.5 L water samples", True),
            (english, True, "covers one of the plots", True),
            (english, True, "covers light every four minutes", False),
            (english, True, "covers light every 15 minutes", False),
            (english, True, "covers 250 water samples", False),
            (english, True, "covers 5 L water samples", True),
            (english, False, "收錄十二個樣區的光照", True),
            (english, False, "收錄12個樣區的光照", True),
            (english, False, "收錄其中一個樣區的光照", True),
            (english, False, "收錄四個樣區的光照", False),
            (chinese, False, "收錄每5分鐘一筆的光照", True),
            (chinese, False, "收錄2條溪的光照", True),
            (chinese, False, "收錄三義的光照", True),
            (chinese, False, "收錄四十種植物的光照", True),
            (chinese, False, "收錄廿種植物的光照", False),
            (chinese, False, "收錄38個測站的光照", False),
            (chinese, False, "收錄①號測站的光照", False),
            (chinese, False, "收錄一九九七年的光照", False),
            (chinese, False, "收錄 ২০২২ 年的光照", False),
            (chinese, True, "covers light in twelve plots", True),
            (chinese, True, "covers batteries running 48 hours", True),
            (chinese, True, "covers light in seven plots", False),
        ):
            self.assert_part(
                explanation, kept and explanation, record, english=is_english
            )
