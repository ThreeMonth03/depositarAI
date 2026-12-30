"""Read the wording of file formats and suffixes in a message."""

import pytest

from depositarai.api.conversation.format_wording import omitted_file_formats
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.mentions import read


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("不要 ZIP 和 SHP", ["exclude", "exclude"]),
        ("只要 CSV，不要 ZIP、SHP", ["", "exclude", "exclude"]),
        ("no ZIP or SHP", ["exclude", "exclude"]),
        ("副檔名不要 a、b", ["exclude", "exclude"]),
        ("雨量 CSV、PDF、JSON 不要", ["exclude"] * 3),
        ("CSV 或 PDF 都不需要", ["exclude"] * 2),
        ("neither CSV nor PDF", ["exclude"] * 2),
        (".zip 和 .rar 都不要", ["exclude"] * 2),
        ("CSV 格式的不要", ["exclude"]),
        ("JSON 檔案請排除", ["exclude"]),
        # The comma ends the list.
        ("不要 ZIP，CSV 就好", ["exclude", ""]),
        ("要 CSV 和 PDF，不要 ZIP", ["", "", "exclude"]),
        ("要 CSV，PDF 不要", ["", "exclude"]),
        # Or it continues the list. Only 都 tells, or else the planner.
        ("no CSV, PDF or ZIP", ["exclude", *["unclear_refusal"] * 2]),
        ("CSV, PDF 都不要", ["exclude", "exclude"]),
        (
            "CSV, PDF and ZIP are not needed",
            ["unclear_refusal", "exclude", "exclude"],
        ),
        # 不要…以外的 asks for these formats.
        ("不要 ZIP 以外的", [""]),
        ("不要 ZIP 和 SHP 以外的", ["", ""]),
        ("不用排除 ZIP 了", ["remove"]),
        ("別再排除 ZIP", ["remove"]),
    ],
)
def test_an_exclusion_covers_the_whole_list(query, cues):
    assert [mention.cue for mention in read_mentions(query)] == cues


@pytest.mark.parametrize(
    ("query", "name", "values"),
    [
        ("有 Excel 的蛾類", "Excel", ("XLSX",)),
        ("moth counts in Excel", "Excel", ("XLSX",)),
        ("an Excel spreadsheet", "Excel", ("XLSX",)),
        # The live reader gives these the formats of any spreadsheet.
        ("蛾類的試算表", "試算表", ("CSV", "XLSX")),
        # The more specific name wins.
        ("蛾類的 Excel 試算表", "Excel 試算表", ("XLSX",)),
        ("moth spreadsheets", "spreadsheets", ("CSV", "XLSX")),
        ("能用 SPSS 開的問卷", "SPSS", ()),
        ("MATLAB files", "MATLAB", ()),
        ("Google Earth 檔", "Google Earth", ()),
        ("Parquet files", "Parquet", ()),
        ("要壓縮檔", "壓縮檔", ()),
    ],
)
def test_reads_programs_that_name_a_file_format(query, name, values):
    assert read(query) == [("formats", name, values, "")]


@pytest.mark.parametrize(
    "query", ["不論有沒有 CSV 都可以", "whether or not there is a CSV"]
)
def test_an_optional_format_can_not_become_a_filter(query):
    assert read(query) == [("formats", "CSV", ("CSV",), "optional")]
    (mention,) = read_mentions(query)
    assert set(allowed_roles(mention, SearchState())) == {"topic", "unsure"}


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("Use CSV instead of PDF", ["", "remove"]),
        ("CSV rather than PDF", ["", "exclude"]),
        ("用 CSV 取代 PDF", ["", "remove"]),
        ("用 CSV 代替 PDF", ["", "remove"]),
        ("CSV 而不是 PDF", ["", "exclude"]),
        ("是 CSV 不是 PDF", ["", "exclude"]),
        ("PDF 不要，改 CSV", ["exclude", ""]),
        ("PDF 替換成 CSV", ["", ""]),
        ("switch from PDF to CSV", ["", ""]),
        ("PDF 和 CSV 我都不想要", ["exclude"] * 2),
        ("PDF 就免了", ["exclude"]),
        # No rule reads this, so the planner decides.
        ("hide the PDF ones", ["unclear_refusal"]),
    ],
)
def test_a_format_that_nothing_rejects_cannot_be_excluded(query, cues):
    mentions = read_mentions(query)
    assert [item.cue for item in mentions] == cues
    for item in mentions:
        refusable = item.cue in {"exclude", "unclear_refusal"}
        assert ("exclude" in allowed_roles(item, SearchState())) == refusable


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("蛾類 KML", [("formats", "KML", ("KML",), "")]),
        ("moths, no KML", [("formats", "KML", ("KML",), "exclude")]),
        ("移除 KML 限制", [("formats", "KML", ("KML",), "remove")]),
        (
            "同時有 KML 和 CSV",
            [
                ("formats", "KML", ("KML",), "together"),
                ("formats", "CSV", ("CSV",), "together"),
            ],
        ),
        (
            ".gpx 和 .kmz 都要",
            [
                ("extensions", ".gpx", ("gpx",), "together"),
                ("extensions", ".kmz", ("kmz",), "together"),
            ],
        ),
        # The negation belongs to the format, not to the period before it.
        (
            "近兩年 KML 不要",
            [
                ("time", "近兩年", ("2023-06-18", "2025-06-18"), ""),
                ("formats", "KML", ("KML",), "exclude"),
            ],
        ),
        # Each period belongs to one format, which one state cannot say.
        (
            "2011 的 KML 或 2016 的 CSV",
            [
                ("time", "2011", (), "unclear_bound"),
                ("formats", "KML", (), ""),
                ("time", "2016", (), "unclear_bound"),
                ("formats", "CSV", (), ""),
            ],
        ),
        # One search can hold both formats, but not one period for each.
        (
            "the 2016 CSV and the 2017 XLSX",
            [
                ("time", "2016", (), "unclear_bound"),
                ("formats", "CSV", ("CSV",), ""),
                ("time", "2017", (), "unclear_bound"),
                ("formats", "XLSX", ("XLSX",), ""),
            ],
        ),
        # A lower and an upper bound are one period for both formats.
        (
            "since 2016 as CSV and KML until 2019",
            [
                ("time", "2016", ("2016", "2016"), "from"),
                ("formats", "CSV", ("CSV",), ""),
                ("formats", "KML", ("KML",), ""),
                ("time", "2019", ("2019", "2019"), "until"),
            ],
        ),
        (
            "2016 年以後的 CSV 和 2019 年以前的 KML",
            [
                ("time", "2016 年", ("2016", "2016"), "from"),
                ("formats", "CSV", ("CSV",), ""),
                ("time", "2019 年", ("2019", "2019"), "until"),
                ("formats", "KML", ("KML",), ""),
            ],
        ),
        # These years and formats combine freely.
        (
            "2016 年或 2017 年的 KML 或 CSV",
            [
                ("time", "2016 年", ("2016", "2016"), "unclear_bound"),
                ("time", "2017 年", ("2017", "2017"), "unclear_bound"),
                ("formats", "KML", ("KML",), ""),
                ("formats", "CSV", ("CSV",), ""),
            ],
        ),
    ],
)
def test_reads_file_values_and_their_wording(query, expected):
    assert read(query) == expected


@pytest.mark.parametrize(
    "query",
    [
        "no files but KML",
        "I don't want anything but the KML files",
        "drop all but KML",
    ],
)
def test_all_but_a_file_asks_for_that_file(query):
    [(_, _, _, cue)] = read(query)
    assert cue == "refused_twice"


def test_a_later_clause_can_name_an_unsupported_format():
    assert omitted_file_formats("雨量，限XLSM") == ["XLSM"]


def test_two_extensions_before_but_belong_together():
    assert [cue for *_, cue in read("only .csv and .pdf but not .zip")] == [
        "together",
        "together",
        "exclude",
    ]
