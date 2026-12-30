"""Read named conditions, their values and changes to limits."""

import pytest

from depositarai.api.conversation.turn.condition_names import lifted_fields
from tests.api.conversation.fixtures.mentions import read
from tests.support.growth import cost_ratio


@pytest.mark.parametrize(
    "query", ["取消格式排除", "Clear the required formats"]
)
def test_half_of_a_file_limit_has_no_values(query):
    assert read(query) == [("other", query, (), "")]


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("不取消格式限制", "formats"),
        ("不要取消格式限制", "formats"),
        ("不可以取消格式限制", "formats"),
        ("沒有要取消格式限制", "formats"),
        ("請不要把格式限制拿掉", "formats"),
        ("不清除年份條件", "time"),
        ("don't remove the format filter", "formats"),
        ("不可以取消發布者限制", "publisher"),
    ],
)
def test_a_negated_waiver_keeps_the_limit(query, field):
    ((*kept, _, cue),) = read(query)
    assert kept[0] == field and cue == "keep"


@pytest.mark.parametrize(
    ("query", "fields"),
    [
        ("改查水獺，年份照舊", ["time"]),
        ("改查水獺，沿用原本的年份", ["time"]),
        ("改查水獺，年份和格式維持不變", ["formats", "time"]),
        ("改查水獺，同一個地區", ["place"]),
        ("改查水獺，資料類型不變", ["data_type"]),
        ("主題換成水獺，其他不變", ["all"]),
        ("水獺，跟之前一樣", ["all"]),
        ("same years, but otters", ["time"]),
        ("switch to otters but keep the format", ["formats"]),
        ("otters with the same filters", ["all"]),
        ("水質保留", []),
        ("森林面積不變", []),
        ("文化保留區", []),
        ("keep bees", []),
        ("不用保留年份", []),
        ("其他格式", []),
    ],
)
def test_reads_the_limits_that_the_message_keeps(query, fields):
    assert [(item[0], item[3]) for item in read(query)] == [
        (field, "keep") for field in fields
    ]


@pytest.mark.parametrize(
    "query", ["取消格式限制", "不要限制格式", "可不可以取消格式限制"]
)
def test_a_waiver_names_its_field(query):
    waiver = query.removeprefix("可不可以")
    assert read(query) == [("formats", waiver, (), "any")]


@pytest.mark.parametrize(
    ("query", "fields"),
    [
        ("格式限制都取消", ["formats"]),
        ("no limits on format", ["formats"]),
        ("條件都取消", ["all"]),
        ("no limits", ["all"]),
        ("取消所有條件", ["all"]),
        ("any time and any format", ["time", "formats"]),
        ("不限年份和格式", ["formats", "time"]),
    ],
)
def test_a_waiver_of_one_field_is_no_waiver_of_all(query, fields):
    assert [item[0] for item in read(query)] == fields


@pytest.mark.parametrize("phrase", ["取消", "remove the "])
def test_reading_a_repeated_word_takes_linear_time(phrase):
    def read(length, ending):
        return [*lifted_fields(phrase + "的" * length + "非" + ending)]

    # Trying each way to split the run would cost 16 times as much.
    assert cost_ratio(read, 2_000, 8_000) < 8


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("環保署發布的空污資料", ["環保署發布"]),
        (
            "data published by the Forestry Bureau",
            ["published by the Forestry Bureau"],
        ),
        ("speed limit signs", []),
        ("土地使用限制", []),
    ],
)
def test_reads_conditions_that_the_state_cannot_hold(query, expected):
    assert read(query) == [("other", text, (), "") for text in expected]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("英文的資料", [("英文的資料", ("eng",), "")]),
        ("找中文的地圖", [("中文", ("zho",), "")]),
        ("華语資料", [("華语", ("zho",), "")]),
        ("想找英文的地震資料", [("英文", ("eng",), "")]),
        ("中文的公車站資料", [("中文", ("zho",), "")]),
        ("英文的拼字", []),
        ("請用英文回答地震資料的問題", []),
        ("datasets in English", [("datasets in English", ("eng",), "")]),
        # The catalog has no code for this one.
        ("日文資料", [("日文資料", (), "")]),
        ("Japanese or English data", [("Japanese or English data", (), "")]),
        ("取消語言限制", [("取消語言限制", (), "any")]),
        ("英文能力測驗", []),
        ("English education only", []),
        ("answer in English only", []),
        ("reply in English only", []),
        ("請用英文回答", []),
        ("請用中文", []),
        ("可以用英文嗎", []),
        ("in English please", []),
        ("用英文寫的資料", []),
        ("English only", [("English", ("eng",), "")]),
        ("in English only", [("English", ("eng",), "")]),
        ("只要英文的", [("英文", ("eng",), "")]),
        ("Chinese only", [("Chinese", ("zho",), "")]),
        ("只要中文的", [("中文", ("zho",), "")]),
        ("no English", [("English", ("eng",), "undecided")]),
    ],
)
def test_reads_the_language_of_a_dataset(query, expected):
    assert read(query) == [("language", *item) for item in expected]


@pytest.mark.parametrize(
    ("query", "phrase"),
    [
        ("有幾筆中文或英文資料？", "中文或英文資料"),
        ("英文、中文的資料", "英文、中文的資料"),
        ("英文版和中文版資料", "英文版和中文版資料"),
        ("找中文或英文的地圖", "中文或英文"),
        ("潮位，語言是英文或中文", "語言是英文或中文"),
        (
            "How many Chinese or English datasets?",
            "Chinese or English datasets",
        ),
        ("datasets in English and Chinese", "datasets in English and Chinese"),
        (
            "datasets in Chinese or in English about tea",
            "datasets in Chinese or in English",
        ),
        ("有幾筆中英文資料？", "中英文資料"),
        ("只要中英文", "中英文"),
    ],
)
def test_two_languages_are_one_choice_in_either_order(query, phrase):
    assert read(query) == [("language", phrase, ("zho", "eng"), "")]


@pytest.mark.parametrize(
    ("query", "phrases"),
    [
        ("datasets in English and Chinese medicine", ["datasets in English"]),
        ("語言是英文、中文古籍", ["語言是英文"]),
        ("語言是英文，中文老街地圖", ["語言是英文"]),
        ("不要中文，英文資料", ["英文資料"]),
        ("not Chinese, English data", ["English data"]),
        ("中文和英文的對照資料", []),
    ],
)
def test_a_language_of_the_subject_or_after_a_comma_is_not_listed(
    query, phrases
):
    expected = [("language", phrase, ("eng",), "") for phrase in phrases]
    assert read(query) == expected


@pytest.mark.parametrize(
    ("query", "language"),
    [
        ("English only, CSV", "English"),
        ("In English, CSV", None),
        ("In English only, CSV", "English"),
        ("只要英文的，CSV", "英文"),
        ("English spelling, CSV", None),
        ("英文拼字，CSV", None),
        ("reply in English only, CSV", None),
    ],
)
def test_language_beside_a_format(query, language):
    expected = [("language", language, ("eng",), "")] if language else []
    assert read(query) == [*expected, ("formats", "CSV", ("CSV",), "")]


@pytest.mark.parametrize(
    ("query", "phrase", "values"),
    [
        ("可以商用的蛙類照片", "可以商用", ("open",)),
        ("frog photos I can use commercially", "use commercially", ("open",)),
        ("can they be used commercially?", "used commercially", ("open",)),
        ("openly licensed frog photos", "openly licensed", ("open",)),
        # 非商業使用 is no 商業使用, and "non-commercial" is not commercial.
        ("非商業使用的蛙類照片", "非商業使用", ("open", "cc-by-nc-sa")),
        (
            "photos for non commercial use",
            "non commercial use",
            ("open", "cc-by-nc-sa"),
        ),
        # Its NC is no NetCDF file, and it is another licence than CC BY.
        ("CC BY-NC-SA 的蛙類照片", "CC BY-NC-SA", ("cc-by-nc-sa",)),
        ("frogs, cc-by-nc-sa 4.0", "cc-by-nc-sa 4.0", ("cc-by-nc-sa",)),
        ("frogs under CC-BY-SA", "CC-BY-SA", ("cc-by-sa",)),
        ("CC BY授權的蛙類照片", "CC BY", ("cc-by",)),
        ("CC BY 4.0 的蛙類照片", "CC BY 4.0", ("cc-by",)),
        # After a number, "cc by" is a unit, but not with a version.
        ("top 10 cc by 4.0 frogs", "cc by 4.0", ("cc-by",)),
        ("top 10 cc by-SA frogs", "cc by-SA", ("cc-by-sa",)),
        ("frogs under CC BY-SA 4.0", "CC BY-SA 4.0", ("cc-by-sa",)),
        ("public domain frogs", "public domain", ("pd", "cc-zero")),
        ("公有领域的蛙类照片", "公有领域", ("pd", "cc-zero")),
        (
            "Creative Commons Zero frogs",
            "Creative Commons Zero",
            ("cc-zero",),
        ),
        # The site has no such dataset, so only a notice can tell.
        ("CC BY-NC 的蛙類照片", "CC BY-NC", ()),
        ("創用 CC BY 的蛙類照片", "創用 CC BY", ("cc-by",)),
        ("創用CC BY-SA 4.0 照片", "創用CC BY-SA 4.0", ("cc-by-sa",)),
        # NC is also the format of NetCDF.
        ("創用 CC BY-NC-SA 照片", "創用 CC BY-NC-SA", ("cc-by-nc-sa",)),
        ("創用 CC BY-NC 的蛙類照片", "創用 CC BY-NC", ()),
        ("BY-NC-SA 授權的蛙類照片", "BY-NC-SA", ("cc-by-nc-sa",)),
        ("BY-NC的蛙類照片", "BY-NC", ()),
        (
            "Creative Commons BY-NC-SA frogs",
            "Creative Commons BY-NC-SA",
            ("cc-by-nc-sa",),
        ),
        # A word processor writes other dashes.
        ("創用CC BY–SA的蛙類照片", "創用CC BY–SA", ("cc-by-sa",)),
        (
            "Creative Commons BY‐NC‐SA frogs",
            "Creative Commons BY‐NC‐SA",
            ("cc-by-nc-sa",),
        ),
        ("BY–NC frogs", "BY–NC", ()),
        ("CC BY — frogs", "CC BY", ("cc-by",)),
        (
            "Creative Commons CC BY-NC-SA frogs",
            "Creative Commons CC BY-NC-SA",
            ("cc-by-nc-sa",),
        ),
    ],
)
def test_reads_the_licence_of_a_dataset(query, phrase, values):
    assert read(query) == [("licence", phrase, values, "")]


def test_a_licence_beside_netcdf_files():
    assert [item[:3] for item in read("創用 CC BY-NC-SA 的 NC 檔")] == [
        ("licence", "創用 CC BY-NC-SA", ("cc-by-nc-sa",)),
        ("formats", "NC", ("NC",)),
    ]


@pytest.mark.parametrize(
    "query",
    [
        *("不限授權", "授權不限", "取消授權條款的限制", "不限授权"),
        *("any licence", "any license is fine", "no licence limit"),
    ],
)
def test_reads_that_the_licence_does_not_matter(query):
    assert [(item[0], item[3]) for item in read(query)] == [("licence", "any")]


@pytest.mark.parametrize(
    "query",
    [
        *("著作權登記統計", "商用車銷售量", "駕駛執照", "copyright cases"),
        *("driving licences", "commercially important fish"),
        # Here cc is a unit.
        "a side-by-side comparison of rivers",
        *("5 cc by–products", "5 cc by-products"),
        *("5 cc by mouth", "dose of 10cc by weight", "650 CC by age"),
    ],
)
def test_reads_no_licence_in_a_subject(query):
    assert read(query) == []


@pytest.mark.parametrize(
    ("query", "phrase"),
    [
        ("可以下載的蛙類照片", "可以下載"),
        ("能直接下载的蛙类照片", "直接下载"),
        ("蛙類照片，要能下載", "能下載"),
        ("frog photos that I can download", "can download"),
        ("downloadable frog photos", "downloadable"),
        ("frog photos available for download", "available for download"),
    ],
)
def test_reads_that_files_must_be_there(query, phrase):
    assert read(query) == [("file_access", phrase, ("available",), "")]


def test_reads_that_files_cannot_be_downloaded():
    assert read("不能下載的蛙類照片") == [
        ("file_access", "能下載", ("available",), "undecided")
    ]


@pytest.mark.parametrize(
    "query", ["檔案下載量統計", "any files about frogs", "app download counts"]
)
def test_reads_no_file_access_in_a_subject(query):
    assert "file_access" not in {item[0] for item in read(query)}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("不限時間", [("time", "不限時間")]),
        ("不限時間的溫泉", [("time", "不限時間")]),
        ("any year is fine", [("time", "any year is fine")]),
        ("溫泉 不限格式", [("formats", "不限格式")]),
        ("any format will do", [("formats", "any format will do")]),
        ("不限副檔名", [("extensions", "不限副檔名")]),
        ("不管哪一年", [("time", "不管哪一年")]),
        ("regardless of format", [("formats", "regardless of format")]),
        ("範圍不限", [("place", "範圍不限")]),
        ("不限地區", [("place", "不限地區")]),
        (
            "不限時間和格式",
            [("formats", "不限時間和格式"), ("time", "不限時間和格式")],
        ),
        (
            "時間、地點都不限",
            [("place", "時間、地點都不限"), ("time", "時間、地點都不限")],
        ),
        ("frogs with no date limit", [("time", "no date limit")]),
        (
            "clear the format restriction",
            [("formats", "clear the format restriction")],
        ),
        ("anywhere is fine", [("place", "anywhere is fine")]),
        ("改成全台", [("place", "全台")]),
        ("全台的蛙類", [("place", "全台")]),
        ("nationwide frog counts", [("place", "nationwide")]),
        ("取消地區限制", [("place", "取消地區限制")]),
        ("什麼時候都可以", [("time", "什麼時候都可以")]),
        ("show all formats", [("formats", "all formats")]),
        (
            "show all formats and all years",
            [("formats", "all formats"), ("time", "all years")],
        ),
        (
            "no format limit and no date limit",
            [("formats", "no format limit"), ("time", "no date limit")],
        ),
        (
            "不限年份和不限格式",
            [("time", "不限年份"), ("formats", "不限格式")],
        ),
        ("rivers from all years", [("time", "all years")]),
        ("顯示所有格式", [("formats", "所有格式")]),
        ("都不限", [("all", "都不限")]),
        ("取消所有條件", [("all", "取消所有條件")]),
        ("clear all filters", [("all", "clear all filters")]),
        ("clear all date filters", [("time", "clear all date filters")]),
        (
            "clear the publisher filter",
            [("publisher", "clear the publisher filter")],
        ),
        ("any data type is fine", [("data_type", "any data type is fine")]),
        ("不限資料類型", [("data_type", "不限資料類型")]),
        # These name a subject.
        ("any time series data", []),
        ("資料類型轉換", []),
        ("book publishers", []),
        ("《不限時間》", []),
        # The reply does not say which limit it lifts.
        ("隨便", []),
    ],
)
def test_reads_closed_phrases_that_lift_a_limit(query, expected):
    assert read(query) == [(*item, (), "any") for item in expected]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("全台東部的溫泉", [("全台", "any"), ("東部", "")]),
        ("全台中部地區的溫泉", [("全台", "any"), ("中部地區", "")]),
        ("全台灣的北部地區", [("台灣的北部地區", "")]),
        ("全台東的溫泉", [("台東", "")]),
        ("不限地區，北部", [("不限地區", "any"), ("北部", "")]),
        ("北部地區都可以", [("北部地區", "")]),
        ("宜蘭縣市都行", [("宜蘭縣", "")]),
        ("東部任何地區都可以", [("東部", "")]),
        ("任何東部地區的溫泉", [("東部地區", "")]),
        (
            "any region in northern Taiwan",
            [("any region", "any"), ("northern Taiwan", "")],
        ),
        # The wording may keep the region or lift it.
        ("北部地區不限", [("北部地區", ""), ("不限", "any")]),
        ("北部都不限", [("北部", ""), ("都不限", "any")]),
        (
            "Yilan area doesn't matter",
            [("Yilan", ""), ("doesn't matter", "any")],
        ),
    ],
)
def test_lifting_the_place_limit_keeps_a_named_region(query, expected):
    read_as = read(query)
    assert [(text, cue) for _, text, _, cue in read_as] == expected
    assert {field for field, *_ in read_as} == {"place"}


@pytest.mark.parametrize(
    ("query", "place", "field", "waiver"),
    [
        ("中部地區任何年份都可以", "中部地區", "time", "任何年份都可以"),
        ("東部地區不限年份", "東部地區", "time", "不限年份"),
        ("宜蘭地區不限格式", "宜蘭", "formats", "不限格式"),
        (
            "東部地區的溫泉，什麼格式都行",
            "東部地區",
            "formats",
            "什麼格式都行",
        ),
        ("任何格式都可以，南部地區", "南部地區", "formats", "任何格式都可以"),
        (
            "northern region, any format is fine",
            "northern region",
            "formats",
            "any format is fine",
        ),
        (
            "southern region reservoirs any year is fine",
            "southern region",
            "time",
            "any year is fine",
        ),
        (
            "any file type is ok in eastern Taiwan",
            "eastern Taiwan",
            "formats",
            "any file type is ok",
        ),
    ],
)
def test_any_lifts_only_the_limit_that_it_is_written_about(
    query, place, field, waiver
):
    read_as = {text: (found, cue) for found, text, _, cue in read(query)}
    assert read_as == {place: ("place", ""), waiver: (field, "any")}


def test_a_run_of_limits_includes_every_name():
    limits = "日期" * 60 + "不限"
    (((start, end), field),) = lifted_fields(limits)
    assert (end, field) == (len(limits), "time")
    assert start == 0


def test_a_long_quotation_counts_as_one_space_in_a_run():
    period = read(f"改查水獺，年份「{'水' * 40}」照舊")
    assert [(item[0], item[3]) for item in period] == [("time", "keep")]
