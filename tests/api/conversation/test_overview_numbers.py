"""Check what survives in the sentence, including its punctuation."""

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.conversation.overview.sentences import checked_sentences
from tests.api.conversation.test_overview import dataset, shown, text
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


def test_a_format_alone_cannot_describe_a_file():
    result = text("收錄雨量，PDF", description="PDF")
    assert "收錄雨量" in result and "PDF" not in result


def test_three_separate_file_years_stay_separate():
    result = text("收錄雨量", file_years=[2018, 2020, 2023])
    assert "2018、2020、2023" in result


@pytest.mark.parametrize(
    "claim", ["reports rainfall in pdfs", "收錄 PDFs 的雨量", "收錄 swat 模擬"]
)
def test_unlisted_formats_and_changed_spellings_are_dropped(claim):
    result = text(
        claim, claim.isascii(), description="SWAT and PDFs", formats=["CSV"]
    )
    assert claim not in result


def test_the_first_clause_can_add_information_to_a_short_title():
    claim = "列出平均值，說明採樣方法"
    assert claim in text(claim, title="雨量平均值")


@pytest.mark.parametrize("query", ["找淡水區潮位", "tides in Tamsui District"])
def test_an_unknown_town_cannot_be_a_full_match(query):
    record = dataset_input(
        1, document("a"), conditions(None, None), place="county:65000100"
    )
    [item] = shown(
        draft(1, "records tides" if query.isascii() else "收錄潮位"),
        datasets=[record],
        request=query,
        english=query.isascii(),
    )
    assert ("partly" if query.isascii() else "部分") in item["text"]


@pytest.mark.parametrize(
    "query", ["2021年與2022年潮位", "tides in 2021 and 2022"]
)
def test_file_years_at_both_ends_are_already_covered(query):
    result = text(
        "records tides" if query.isascii() else "收錄潮位",
        query.isascii(),
        query,
        coverage={"start": "2021", "end": "2022"},
        file_years=[2021, 2022],
    )
    assert "2021–2022" in result
    assert "file names" not in result and "檔名" not in result


@pytest.mark.parametrize(
    ("description", "claim"),
    [
        ("大安區", "記錄臺灣北部的雨量"),
        ("大安區", "records rainfall in northern Taiwan"),
        ("臺北市、臺中市、大安區", "記錄臺北市大安區雨量"),
        ("臺北市、宜蘭縣、大安區", "記錄臺北市大安區雨量"),
        ("臺北市、基隆市、中山區", "記錄臺北市中山區雨量"),
        ("大安區", "記錄臺北市雨量"),
    ],
)
def test_a_shared_district_needs_unambiguous_evidence(description, claim):
    result = text(
        claim, claim.isascii(), claim, title="Tides", description=description
    )
    assert claim not in result


def test_a_county_does_not_resolve_an_ambiguous_river_across_fields():
    words = "記錄臺北市大安河雨量"
    assert words not in text(words, title="臺北市", description="大安河")


def test_a_denial_of_a_place_needs_no_positive_evidence():
    words = "記錄嘉義市雨量，未提及臺南市"
    assert words in text(words, title="雨量", description="嘉義市")


def test_a_county_on_a_multi_county_card_can_support_a_place():
    facts = conditions(None, None)
    facts["extent"] = {
        "provenance": "inferred_region",
        "codes": ["10008070", "67000010"],
    }
    record = dataset_input(1, document("a"), facts, place="county:65000100")
    words = "收錄南投縣雨量"
    [item] = shown(draft(1, words), datasets=[record])
    assert words in item["text"] and item["field"] == "place"
    assert "部分" in item["text"]
    words = "收錄中部雨量"
    [item] = shown(draft(1, words), datasets=[record])
    assert words not in item["text"]


def test_a_cut_inside_a_region_keeps_only_the_years_source():
    title = "the northern part of Taiwan"
    record = dataset(title=title, description="2019 rainfall")
    words = f"shows 2019 rainfall in {title} Oxford"
    [item] = shown(draft(1, words), datasets=[record], english=True)
    assert "in the northern part." in item["text"]
    assert item["field"] == "description"


def test_a_confirmed_partial_match_can_lead_the_summary():
    first = draft(1, "收錄雨量")
    assert not shown(first, confirmed_sources=[2])
    second = draft(2, "收錄水溫", "partly")
    items = shown(first, second, confirmed_sources=[2])
    assert [item["sources"] for item in items] == [[1], [2]]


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
