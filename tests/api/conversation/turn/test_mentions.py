"""Read each written condition once, with the value the state would hold."""

import re
from dataclasses import replace
from itertools import permutations

import pytest

from depositarai.api.conversation.dates.calendar_masking import (
    with_breaks,
    without_quantities,
)
from depositarai.api.conversation.dates.civil_dates import stated_years
from depositarai.api.conversation.places.matching import _near_place
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.condition_names import lifted_fields
from depositarai.api.conversation.turn.file_polarity import (
    file_polarity,
    nearby_refusal,
)
from depositarai.api.conversation.turn.mention_parts import (
    Found,
    unread,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.turn.wording import subject_refusals
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.publishers import names_from_labels
from tests.api.conversation.fixtures.mentions import CLOCK, read

TAIPEI = "63000"


NEW_TAIPEI = "65000"


YILAN = "10002"


HUALIEN = "10015"


TAITUNG = "10014"


CHIAYI_COUNTY = "10010"


CHIAYI_CITY = "10020"


@pytest.mark.parametrize(
    ("query", "phrase", "label"),
    [
        ("找台北市政府發布的空氣品質", "台北市政府發布", "臺北市政府"),
        ("由中央研究院提供的土壤", "由中央研究院提供", "中央研究院"),
        ("臺南市政府發布的潮位", "臺南市政府發布", "臺南市政府"),
        ("環保署發布的空污", "環保署發布", "環保署"),
        ("環境部發布的空污", "環境部發布", "環境部"),
        (
            "published by BAY LAB EAST",
            "published by BAY LAB EAST",
            "Bay Lab East",
        ),
        (
            "issued by Bay Lab (A+B)",
            "issued by Bay Lab (A+B)",
            "Bay Lab (A+B)",
        ),
        ("released by STRAßE LAB", "released by STRAßE LAB", "Straße Lab"),
        ("provided by İzmir Lab", "provided by İzmir Lab", "İzmir Lab"),
        ("北岸中心發布的潮位", "北岸中心發布", "北岸中心股份有限公司"),
        (
            "北岸中心有限公司出版的潮位",
            "北岸中心有限公司出版",
            "北岸中心有限公司",
        ),
        (
            "published by 北岸中心股份有限公司",
            "published by 北岸中心股份有限公司",
            "北岸中心股份有限公司",
        ),
    ],
)
def test_publisher_phrase_keeps_its_words_and_longest_label(
    query, phrase, label
):
    labels = [label, "臺南", "Bay Lab", "環保署", "環境部", label]
    if "有限公司" in phrase:
        labels += ["北岸中心有限公司", "北岸中心股份有限公司"]
    (item,) = read_mentions(query, publisher_labels=labels)
    assert (item.field, item.text, item.values) == (
        "publisher",
        phrase,
        (label,),
    )
    assert item.source == query
    assert item.span == (
        query.index(phrase),
        query.index(phrase) + len(phrase),
    )


@pytest.mark.parametrize(
    ("query", "labels"),
    [
        ("北岸中心發布的潮位", ["北岸中心股份有限公司", "北岸中心有限公司"]),
        ("北岸中心發布的潮位", ["北岸中心股份有限公司", "北岸中心"]),
        ("找台北市政府發布的空氣品質", ["台北市政府", "臺北市政府"]),
        ("published by Bay Lab", ["Bay Lab", "BAY LAB"]),
        ("published by Bay Lab or East Lab", ["Bay Lab"]),
        ("published by Bay Lab, or East Lab", ["Bay Lab"]),
        ("tides not by Bay Lab or East Lab", ["Bay Lab"]),
        ("published by EastBay Lab", ["Bay Lab"]),
        ("published by theBay Lab", ["Bay Lab"]),
        ("published by East Bay Lab", ["Bay Lab"]),
        ("published by Bay Lab West", ["Bay Lab"]),
        ("臺南市政府或中央研究院發布的潮位", ["中央研究院"]),
        ("臺南市政府、中央研究院發布的潮位", ["中央研究院"]),
        ("published by Bay Labs", ["Bay Lab"]),
        ("published by Bay Lab_2", ["Bay Lab"]),
        ("published by Unknown", ["published by", "Bay Lab"]),
        ("published by Academia Sinica", ["中央研究院"]),
        ("published by Bay Lab", []),
        ("published by Bay Lab", ["Bay Lab", "Bay Lab有限公司"]),
        ("published by Bay Lab", ["Bay Lab East"]),
        ("環保署發布的空污", ["環境部"]),
        ("臺南市政府發布的潮位", ["臺南"]),
    ],
)
def test_unresolved_publisher_keeps_the_notice(query, labels):
    original = read_mentions(query)
    (item,) = original
    assert item.field == "other"
    found = read_mentions(query, publisher_labels=labels)
    assert found == original
    result = apply_roles(
        SearchState(), found, {"1": "include"}, "潮位", "new_search"
    )
    assert result.state.publisher is None
    assert result.placed == {"1": "notice"}
    assert item.text in result.notices[0]


@pytest.mark.parametrize(
    "query",
    [
        "生態檢核資料",
        "生態檢核發布的資料",
        "《published by Bay Lab》",
        "《臺南市政府發布的潮位》",
        "2020 年發布的資料",
        "clear the publisher filter",
    ],
)
def test_quotes_and_unlisted_names_stay_out(query):
    labels = ["Bay Lab", "臺南市政府", "臺北市政府"]
    assert read_mentions(
        query, CLOCK, publisher_labels=labels
    ) == read_mentions(query, CLOCK)


@pytest.mark.parametrize(
    ("query", "phrase", "label"),
    [
        ("找台大發布的資料", "台大發布", "國立臺灣大學 (臺大)"),
        ("由ODC提供的資料", "由ODC提供", "Ocean Data Center (ODC)"),
        (
            "找Ocean Data Center出版的海流",
            "Ocean Data Center出版",
            "Ocean Data Center (ODC)",
        ),
        (
            "找臺南市文化局提供的資料",
            "臺南市文化局提供",
            "臺南市文化局 Tainan Culture Bureau",
        ),
        (
            "找北岸海洋觀測站發布的潮位",
            "北岸海洋觀測站發布",
            "北岸海洋觀測站 North Coast Station",
        ),
    ],
)
def test_known_spelling_before_a_verb_keeps_the_whole_span(
    query, phrase, label
):
    names = names_from_labels([label, "文化局", "觀測站"])
    (item,) = read_mentions(query, publisher_names=names)
    assert item.field == "publisher"
    assert item.values == (label,)
    assert item.text == phrase
    assert query[slice(*item.span)] == phrase


@pytest.mark.parametrize(
    "query",
    [
        "找《台大發布的資料》",
        "找「台大」發布的資料",
        "找台大校園樹木",
        "找XODC發布的資料",
        "找另一個ODC提供的資料",
        "找台大發布或ODC提供的資料",
    ],
)
def test_publisher_stays_open_for_topics_quotes_and_alternatives(query):
    names = names_from_labels(
        ["國立臺灣大學 (台大)", "Ocean Data Center (ODC)"]
    )
    assert not any(
        m.field == "publisher"
        for m in read_mentions(query, publisher_names=names)
    )


@pytest.mark.parametrize(
    "query",
    [
        "找台大或ODC發布的資料",
        "找台大、ODC發布的資料",
        "Find tides published by ODC or 台大",
    ],
)
def test_alternatives_with_verified_short_names(query):
    labels = ["國立臺灣大學 (台大)", "Ocean Data Center (ODC)"]
    (item,) = read_mentions(query, publisher_labels=labels)
    assert item.field == "publisher"
    assert set(item.values) == set(labels)


def test_refusal_before_a_short_name_cannot_include_the_publisher():
    names = names_from_labels(["國立臺灣大學 (台大)"])
    found = read_mentions("不要台大發布的資料", publisher_names=names)
    (item,) = found
    assert item.cue == "undecided"
    assert "include" not in allowed_roles(item, SearchState())
    result = apply_roles(
        SearchState(), found, {"1": "include"}, "校園", "new_search"
    )
    assert result.state.publisher is None


def test_publisher_beside_a_date_place_and_format():
    query = "去年，台北市政府發布的空氣品質，花蓮，CSV"
    found = read_mentions(query, CLOCK, publisher_labels=["臺北市政府"])
    assert [(m.field, m.text) for m in found] == [
        ("time", "去年"),
        ("publisher", "台北市政府發布"),
        ("place", "花蓮"),
        ("formats", "CSV"),
    ]
    for item in found:
        assert query[slice(*item.span)] == item.text


@pytest.mark.parametrize(
    "query",
    [
        "雨量，水利署發布，CSV",
        "雨量，水利署發布，臺北",
        "雨量，不要水利署發布，2020年",
        "雨量，排除水利署發布，CSV",
    ],
)
def test_a_condition_after_a_comma_keeps_the_publisher(query):
    first, second = read_mentions(query, publisher_labels=["水利署"])
    assert (first.field, first.values) == ("publisher", ("水利署",))
    assert second.field in {"formats", "place", "time"}


@pytest.mark.parametrize("joined", ["、", "，或", "和", " 或 "])
def test_a_list_after_the_verb_needs_the_next_name(joined):
    query = f"水利署發布{joined}臺南市政府的雨量"
    known = read_mentions(query, publisher_labels=["水利署", "臺南市政府"])
    assert [item.values for item in known] == [("水利署",), ("臺南市政府",)]
    (item,) = read_mentions(query, publisher_labels=["水利署"])
    assert (item.field, item.text) == ("other", "水利署發布")


PUBLISHERS = (
    *("Moon Lab", "Moon Lab East", "Bay Lab", "East Lab", "Café"),
    *("Water", "English", "Data", "Taipei 2022", "Ocean Data Center (ODC)"),
    *("海星研究所", "研究所", "臺北市政府", "環境部", "農業部", "臺南"),
    *("甲院", "乙院", "丙院", "112~113年高雄市生態檢核工作計畫"),
)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Sea levels in 2021, by Moon Lab", ["Moon Lab"]),
        ("海溫，海星研究所的資料，CSV", ["海星研究所"]),
        ("history of Moon Lab East", ["Moon Lab East"]),
        ("去年，112~113年高雄市生態檢核工作計畫", [PUBLISHERS[-1]]),
        ("published by the Moon Lab", ["published by the Moon Lab"]),
        # Only a whole word is a name, but a Han character can touch it.
        ("Moon Labs, XMoon Lab, Moon Lab2", []),
        ("Caféine, ÉCafé, Café2", []),
        ("Café的菜單", ["Café"]),
        ("İzmir tides by Moon Lab", ["Moon Lab"]),
        # A short name can be an ordinary word. A title beside it helps.
        ("tides by ODC", []),
        ("tides by Moon Lab or ODC", ["Moon Lab or ODC"]),
        ("tides by ODC or Moon Lab", ["ODC or Moon Lab"]),
        # Names with only list signs between them are one choice.
        ("Moon Lab, Bay Lab and East Lab", ["Moon Lab, Bay Lab and East Lab"]),
        ("農業部或是環境部的空氣品質", ["農業部或是環境部"]),
        ("農業部或者環境部的空氣品質", ["農業部或者環境部"]),
        ("甲院、乙院、丙院發布的潮位", ["甲院、乙院、丙院發布"]),
        ("不要甲院、乙院、丙院發布的", ["不要甲院、乙院、丙院發布"]),
        ("甲院發布、CSV", ["甲院發布"]),
        ("Moon Lab and the tides of East Lab", ["Moon Lab", "East Lab"]),
        # A comma alone can also end a clause.
        ("tides by Moon Lab, water", ["Moon Lab", "water"]),
        ('Moon Lab, "Bay Lab" or East Lab', ["Moon Lab", "East Lab"]),
        ("臺北市政府、高雄市的雨量，不要環境部的", ["臺北市政府", "環境部"]),
        (
            "tides by Moon Lab or not by East Lab",
            ["Moon Lab", "not by East Lab"],
        ),
        # The same name again gets no second number.
        ("water, Water and more water", ["water"]),
        ("Moon Lab tides, published by Moon Lab", ["published by Moon Lab"]),
        # Other conditions explain the words of these names.
        ("rainfall in Taipei 2022", []),
        ("臺南的雨量", []),
        ("臺北市政府或臺南的雨量", ["臺北市政府"]),
        ("English data", []),
        ("tides in English", []),
        ("臺北市政府附近的公廁", []),
        # A publishing word asks for the publisher.
        ("published by Taipei 2022", ["published by Taipei 2022"]),
        ("published by English", ["published by English"]),
        ("臺南發布的雨量", ["臺南發布"]),
        ('"Moon Lab" tides', []),
    ],
)
def test_which_publishers_a_message_names(query, expected):
    found = read_mentions(query, CLOCK, publisher_labels=PUBLISHERS)
    names = [item for item in found if item.field == "publisher"]
    assert [item.text for item in names] == expected
    # The visitor asks for the publisher with these words.
    asking = re.compile("published by|not by|發布")
    assert not any(item.bare and asking.search(item.text) for item in names)
    assert all(item.bare or asking.search(item.text) for item in names)
    for item in found:
        assert query[slice(*item.span)] == item.text


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("by Moon Lab and not PDF", ["by Moon Lab and not", "PDF"]),
        ("by Moon Lab and only CSV", ["by Moon Lab and only", "CSV"]),
        ("by Moon Lab and in Taipei", ["by Moon Lab and", "Taipei"]),
        (
            "by Moon Lab, Bay Lab and East Lab and not PDF",
            ["by Moon Lab, Bay Lab and East Lab and not", "PDF"],
        ),
        # Without other words between them, the format is a part of the list.
        ("by Moon Lab and CSV", ["by Moon Lab and CSV"]),
    ],
)
def test_a_publisher_phrase_ends_before_the_next_condition(query, expected):
    query = f"Tainan tides published {query}"
    _, *found = read_mentions(query, publisher_labels=PUBLISHERS)
    phrase, *others = expected
    assert [item.text for item in found] == [f"published {phrase}", *others]
    assert found[0].field == "other"


@pytest.mark.parametrize(
    ("query", "field", "text"),
    [
        ("潮位 由海星研究所提供", "publisher", "由海星研究所提供"),
        ("潮位 由 海星研究所 提供", "publisher", "由 海星研究所 提供"),
        ("潮位 不要由海星研究所提供", "publisher", "不要由海星研究所提供"),
        ("Labrador 由海星研究所提供", "publisher", "由海星研究所提供"),
        ("港務局 或 由海星研究所提供", "other", "港務局 或 由海星研究所提供"),
        ("港務局 OR 由海星研究所提供", "other", "港務局 OR 由海星研究所提供"),
    ],
)
def test_a_space_can_stand_before_a_publisher_phrase(query, field, text):
    (item,) = read_mentions(query, publisher_labels=PUBLISHERS)
    assert (item.field, item.text) == (field, text)
    assert item.cue == ("undecided" if "不要" in query else "")


def test_words_of_publishing_without_a_publisher_give_no_notice():
    assert read_mentions("paintings not by hand") == ()
    # The verb says when, or its publisher starts with a place.
    for query, field, text in (
        ("2020年發布的雨量", "time", "2020年"),
        ("中和區公所發布的公告", "place", "中和區"),
    ):
        (item,) = read_mentions(query)
        assert (item.field, item.text) == (field, text)


def test_a_name_with_two_owners_joins_no_list():
    names = {"moon lab": ("Moon Lab",), "wind lab": ()}
    (item,) = read_mentions("Wind Lab or Moon Lab", publisher_names=names)
    assert (item.text, item.values) == ("Moon Lab", ("Moon Lab",))
    (item,) = read_mentions(
        "tides published by Moon Lab or Wind Lab", publisher_names=names
    )
    assert item.field == "other"


def test_a_title_counts_beside_its_short_name():
    names = dict.fromkeys(("moon lab", "ml"), ("Moon Lab",))
    for query in ("ML or Moon Lab", "ML is the Moon Lab"):
        (item,) = read_mentions(query, publisher_names=names)
        assert item.text.endswith("Moon Lab")
        assert item.values == ("Moon Lab",)
        assert item.bare


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Tides, in English only", ["English"]),
        ("氣溫，英文版", ["英文"]),
        ("English or Chinese", ["English", "Chinese"]),
        ("answer in English", ["English"]),
        ("Englishman", []),
        # The place comes first in 臺中文化資產.
        ("臺中文化資產", []),
        ("中文、中文、中文", ["中文"]),
    ],
)
def test_a_bare_language_is_only_offered(query, expected):
    found = [m for m in read_mentions(query) if m.field == "language"]
    assert [item.text for item in found] == expected
    assert all(item.bare for item in found)
    for item in found:
        assert {"include", "topic"} <= {*allowed_roles(item, SearchState())}


@pytest.mark.parametrize("name", ["Englİsh", "Englısh", "ENGLISH"])
def test_a_language_with_another_letter_i_is_the_same_language(name):
    (item,) = read_mentions(f"{name} lessons")
    assert (item.text, item.values, item.bare) == (name, ("eng",), True)


def test_the_other_conditions_of_a_name_keep_their_numbers():
    found = read_mentions(
        "water and soil in Taipei, 2020, CSV, by Moon Lab, 臺中文化資產",
        publisher_labels=["Water", "Soil", "Moon Lab"],
    )
    assert [(item.field, item.values) for item in found] == [
        ("publisher", ("Water", "Soil")),
        ("place", ("county:63000",)),
        ("time", ("2020", "2020")),
        ("formats", ("CSV",)),
        ("publisher", ("Moon Lab",)),
        ("place", ("county:66000",)),
    ]


def test_an_alternative_with_its_own_refusal_is_no_wish():
    found = read_mentions(
        "tides by Moon Lab or not by East Lab",
        publisher_labels=["Moon Lab", "East Lab"],
    )
    wanted, refused = found
    assert "include" in allowed_roles(wanted, SearchState())
    assert "include" not in allowed_roles(refused, SearchState())
    # With a verb in the second part, the first refusal covers no whole list.
    (item,) = read_mentions(
        "tides not by Moon Lab, or published by East Lab",
        publisher_labels=["Moon Lab", "East Lab"],
    )
    assert item.field == "other"


def test_publisher_label_can_include_a_comma_and_a_place():
    name = "Department of Health, Taipei City Government"
    query = f"datasets published by {name}"
    (item,) = read_mentions(
        query, publisher_labels=["Department of Health", name]
    )
    assert item.values == (name,)
    assert item.text == f"published by {name}"


def test_each_publisher_phrase_uses_the_same_catalog():
    query = "published by Bay Lab, not issued by East Lab"
    found = read_mentions(
        query, publisher_labels=iter(["Bay Lab", "East Lab"])
    )
    assert [item.values for item in found] == [("Bay Lab",), ("East Lab",)]
    assert found[1].cue == "undecided"


def test_an_exclusion_stays_at_its_own_place():
    taipei = ("place", "Taipei", (f"county:{TAIPEI}",), "")
    new = ("place", "New Taipei City", (f"county:{NEW_TAIPEI}",), "exclude")
    assert read("Taipei, not New Taipei City") == [taipei, new]
    assert read("Taipei, not Taipei City Government data") == [taipei]
    assert read("New Taipei City, not Taipei") == [
        (*new[:3], ""),
        (*taipei[:3], "exclude"),
    ]
    assert read("Taipei, not New Taipei City, not Taipei") == [
        (*taipei[:3], "exclude"),
        new,
    ]
    assert read("exclude Taipei, include New Taipei City") == [
        ("place", "Taipei", (f"county:{TAIPEI}",), "exclude"),
        ("place", "New Taipei City", (f"county:{NEW_TAIPEI}",), ""),
    ]
    assert read("不要新北市板橋區的公廁")[0][3] == "exclude"
    for query in (
        "stops in Taipei, not Taipei City Government reports",
        "台北的站牌，不要台北市政府發布的",
    ):
        assert read(query)[0][3] == ""
    # The name also stands before the exclusion.
    assert [item[3] for item in read("花蓮或宜蘭的公廁，不要花蓮")] == [
        "exclude",
        "",
    ]


@pytest.mark.parametrize("query", ["最新的蛙類", "最新蛙類資料"])
def test_reads_a_wish_for_the_newest_data_as_an_order(query):
    assert read(query) == [("other", "最新", (), "latest")]


@pytest.mark.parametrize(
    "query",
    [
        "Tides near Taipei Station",
        "Air quality near Taipei in Japan",
        "rainfall near Taipei in the United States",
        "rainfall near Taipei in the Netherlands",
        "rainfall near Taipei in an unnamed country",
        "rainfall near Taipei in the mountains",
    ],
)
def test_near_cannot_shorten_a_different_anchor_to_the_city(query):
    assert all(item.cue != "nearby" for item in read_mentions(query, CLOCK))


@pytest.mark.parametrize("query", ["Newest road data", "Tides, newest first"])
def test_newest_requests_the_same_order_as_latest(query):
    [(field, text, values, cue)] = read(query)
    assert (field, text.lower(), values, cue) == (
        "other",
        "newest",
        (),
        "latest",
    )


def test_phrases_read_together_as_they_read_alone():
    phrases = (
        "1990年代",
        "五年內",
        "去年",
        "2009到2004",
        "結束年是2012",
        "SPSS 檔",
        "桃竹苗",
        "取消格式限制",
        "最新",
    )
    for first, second in permutations(phrases, 2):
        together = [item[:3] for item in read(f"{first}，{second}")]
        alone = [item[:3] for item in read(first) + read(second)]
        assert together == alone


@pytest.mark.parametrize(
    ("query", "count"),
    [
        ("2004年底到2007年中到2009年初的蛙類", 1),
        ("民國九十九年內，去年的10月", 2),
        ("hives last year in October, October of last year", 2),
        ("2009年10月至今，五年內", 2),
        ("全台南部地區，台南市的 Excel 試算表", 4),
        ("2004到2009，2010-15，2012年第二季到第三季", 4),
        ("不要 PDF，取消所有條件，不限年份", 3),
    ],
)
def test_two_mentions_never_own_the_same_characters(query, count):
    mentions = read_mentions(query, CLOCK)
    assert len(mentions) == count
    end = 0
    for mention in mentions:
        start, stop = mention.span
        assert end <= start < stop
        assert query[start:stop] == mention.text
        end = stop


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("宜蘭的溫泉", [("宜蘭", (f"county:{YILAN}",), "")]),
        ("只看宜蘭的溫泉", [("宜蘭", (f"county:{YILAN}",), "only")]),
        ("Hualien hot springs", [("Hualien", (f"county:{HUALIEN}",), "")]),
        ("宜蘭以外的溫泉", [("宜蘭", (f"county:{YILAN}",), "exclude")]),
        ("南部的溫泉", [("南部", ("region:南部",), "")]),
        (
            "嘉義的溫泉",
            [
                (
                    "嘉義",
                    (f"county:{CHIAYI_COUNTY}", f"county:{CHIAYI_CITY}"),
                    "",
                )
            ],
        ),
        ("韓國溫泉", [("韓國", (), "")]),
        ("中台灣的溫泉", [("中台灣", ("region:中部",), "")]),
        # Several counties that match no catalog region.
        ("桃竹苗的溫泉", [("桃竹苗", (), "")]),
        ("大台北地區的溫泉", [("大台北地區", (), "")]),
        ("mid Taiwan hot springs", [("mid Taiwan", (), "")]),
        ("高屏溪", []),
        ("取消宜蘭限制", [("宜蘭", (f"county:{YILAN}",), "remove")]),
        ("不要拿掉花蓮", [("花蓮", (f"county:{HUALIEN}",), "keep")]),
        (
            "新竹附近的道路",
            [("新竹", ("county:10004", "county:10018"), "nearby")],
        ),
        ("那附近的溫泉", [("附近", (), "nearby")]),
        ("宜蘭附近的溫泉", [("宜蘭", (f"county:{YILAN}",), "nearby")]),
        ("springs near Yilan", [("Yilan", (f"county:{YILAN}",), "nearby")]),
        (
            "宜蘭 3 公里內的溫泉",
            [("宜蘭", (f"county:{YILAN}",), ""), ("3 公里內", (), "")],
        ),
        (
            "座標 24.7,121.7 半徑 3 公里的溫泉",
            [
                (
                    "座標 24.7,121.7 半徑 3 公里",
                    ("radius:121.7000000,24.7000000,3.000000",),
                    "",
                )
            ],
        ),
    ],
)
def test_reads_places_with_every_possible_area(query, expected):
    assert read(query) == [("place", *item) for item in expected]


def test_repeated_condition_has_one_number_for_each_place():
    assert read("《2006年植被圖》，2006年的") == [
        ("time", "2006年", ("2006", "2006"), "topic"),
        ("time", "2006年", ("2006", "2006"), ""),
    ]
    assert read("KML 地圖，不要 KML") == [
        ("formats", "KML", ("KML",), ""),
        ("formats", "KML", ("KML",), "exclude"),
    ]


def test_numbers_follow_the_written_order():
    query = "宜蘭 2015年以後的溫泉，要 CSV，不限地區"
    assert [mention.text for mention in read_mentions(query, CLOCK)] == [
        "宜蘭",
        "2015年",
        "CSV",
        "不限地區",
    ]


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("雨量，台中不需要、嘉義縣需要", ["exclude", ""]),
        ("雨量，台中不要，花蓮要", ["exclude", ""]),
        ("雨量，花蓮要、台中不要", ["", "exclude"]),
        ("花蓮和台中不需要，台南需要", ["exclude", "exclude", ""]),
        ("不要台中、花蓮", ["exclude", "exclude"]),
        ("不要嘉義、不要臺南", ["exclude", "exclude"]),
        ("台北市、台北市都不要", ["exclude"]),
        ("台中、花蓮、台中都不要", ["exclude", "exclude"]),
        ("rainfall in Hualien, not Taichung", ["", "exclude"]),
        ("rainfall, Taichung not needed, Tainan needed", ["exclude", ""]),
        ("rainfall for Tainan but not Taichung", ["", "exclude"]),
        (
            "除了台北以外，也要台南，不要高雄",
            ["refused_twice", "", "exclude"],
        ),
    ],
)
def test_a_refusal_covers_only_the_places_beside_it(query, cues):
    places = [item for item in read_mentions(query) if item.field == "place"]
    assert [item.cue for item in places] == cues


@pytest.mark.parametrize(
    ("simplified", "traditional"),
    [
        ("云林县", "雲林縣"),
        ("嘉义县", "嘉義縣"),
        ("台东县", "臺東縣"),
        ("屏东县", "屏東縣"),
        ("宜兰县", "宜蘭縣"),
        ("花莲县", "花蓮縣"),
        ("桃园市", "桃園市"),
        ("金门县", "金門縣"),
        ("连江县", "連江縣"),
        ("彰化县", "彰化縣"),
        ("宜兰", "宜蘭"),
        ("屏东", "屏東"),
        ("桃园", "桃園"),
    ],
)
def test_a_county_reads_alike_in_both_scripts(simplified, traditional):
    for query in (
        "{}的溫泉",
        "{}附近的溫泉",
        "離{}最近的測站",
        "只限{}的雨量",
        "不要{}的雨量",
        "{}和高雄市的地震",
        "{}溪流域水質",
        "{}結義的繪本",
        "找「{}志」",
    ):
        one = read_mentions(query.format(simplified))
        other = read_mentions(query.format(traditional))
        assert [replace(item, text="") for item in one] == [
            replace(item, text="") for item in other
        ]
        assert [item.text for item in one] == [
            item.text.replace(traditional, simplified) for item in other
        ]
    assert read_mentions(f"{simplified}的溫泉")[0].values


@pytest.mark.parametrize("name", ["台东县", "臺東縣"])
def test_the_nearest_place_leaves_the_topic_in_both_scripts(name):
    query = f"離{name}最近的測站"
    (mention,) = read_mentions(query)
    applied = apply_roles(
        SearchState(), (mention,), {"1": "near"}, query, "new_search"
    )
    assert applied.state == SearchState(topic="測站", place=f"near:{TAITUNG}")


@pytest.mark.parametrize(
    "query",
    [
        "published by Bay Lab or published by East Lab",
        "找臺南市政府發布的資料或臺北市政府發布的資料",
        "找臺北市政府發布的資料或臺南市政府發布的資料",
        "不要臺北市政府發布或臺南市政府提供的資料",
    ],
)
def test_publisher_alternatives_leave_one_notice(query):
    labels = ["Bay Lab", "East Lab", "臺南市政府", "臺北市政府"]
    found = read_mentions(query, publisher_labels=labels)
    (item,) = found
    assert item.field == "other"
    assert item.text == query.removeprefix("找")
    result = apply_roles(
        SearchState(), found, {"1": "include"}, "潮位", "new_search"
    )
    assert result.state.publisher is None
    assert len(result.notices) == 1


@pytest.mark.parametrize(
    "query",
    [
        "published by Bay Lab, or East Lab",
        "published by East Lab, or Bay Lab",
        "not by Bay Lab or East Lab",
        "not by East Lab or Bay Lab",
        "published by Bay Lab and East Lab",
        "找臺南市政府或臺北市政府發布的資料",
        "找臺南市政府、臺北市政府發布的資料",
    ],
)
def test_known_alternatives_share_one_role(query):
    labels = ["Bay Lab", "East Lab", "臺南市政府", "臺北市政府"]
    (item,) = read_mentions(query, publisher_labels=labels)
    assert item.field == "publisher"
    assert item.values == tuple(
        sorted((name for name in labels if name in query), key=query.index)
    )
    if query.startswith("not"):
        assert "include" not in allowed_roles(item, SearchState())


def test_two_verbs_share_one_publisher():
    query = "農業部發布或提供的資料"
    (item,) = read_mentions(query, publisher_labels=["農業部"])
    assert item.values == ("農業部",)
    assert item.text == "農業部發布或提供"


@pytest.mark.parametrize(
    ("query", "phrase", "label", "before"),
    [
        ("台南 農業部發布的水質", "農業部發布", "農業部", "place"),
        ("CSV 農業部發布", "農業部發布", "農業部", "formats"),
        ("找 ODC 發布的資料", "ODC 發布", "Ocean Data Center (ODC)", ""),
        ("由 NTU 提供的資料", "由 NTU 提供", "國立臺灣大學 (NTU)", ""),
        ("台南水質 農業部提供", "農業部提供", "農業部", "place"),
        (
            "找 Ocean Data Center 發布",
            "Ocean Data Center 發布",
            "Ocean Data Center (ODC)",
            "",
        ),
    ],
)
def test_spaces_before_chinese_verbs(query, phrase, label, before):
    found = read_mentions(query, publisher_labels=[label])
    assert [m.field for m in found[:-1]] == ([before] if before else [])
    assert found[-1].text == phrase
    assert found[-1].values == (label,)
    assert query[slice(*found[-1].span)] == phrase


@pytest.mark.parametrize("query", ["由臺北發布的資料", "published by Taipei"])
def test_explicit_publisher_place_is_not_a_location(query):
    (item,) = read_mentions(query)
    assert item.field == "other"
    assert not item.values


def test_spaced_names_share_one_choice():
    query = "找 ODC 或 NTU 發布的資料"
    (item,) = read_mentions(query, publisher_labels=["ODC", "NTU"])
    assert item.values == ("ODC", "NTU")


def test_explicit_publisher_after_a_place_keeps_only_the_first_place():
    found = read_mentions("台南 由臺北發布的資料")
    assert [(item.field, item.text) for item in found] == [
        ("place", "台南"),
        ("other", "由臺北發布"),
    ]


def test_subject_between_publishing_verbs_does_not_select_the_first():
    query = "找農業部發布的水質或臺北市政府發布的水質"
    found = read_mentions(query, publisher_labels=["農業部", "臺北市政府"])
    (item,) = found
    assert item.field == "other"
    assert "臺北市政府" in item.text


def test_the_spaces_of_a_long_quotation_are_read_once():
    # Splitting the spaces in every way needs minutes for these inputs.
    spaces = " " * 4_000
    assert file_polarity("", f"{spaces}x") is None
    assert file_polarity("", f"{spaces}不需要") == "exclude"
    assert _near_place(f"around{spaces}，水質") is None
    assert _near_place(f"around{spaces}Taipei for rain") == "Taipei"
    assert without_quantities(f"資料量{spaces}水 3 筆") == (
        f"資料量{spaces}水    "
    )
    spaces = " " * 30_000
    assert not stated_years(f"10月{spaces}水")
    assert not [*lifted_fields(f"任何{spaces}水")]
    assert [*lifted_fields(f"任何{spaces}條件")]


def test_unread_items_look_at_each_found_span_once():
    class Item:
        reads = 0

        @property
        def span(self):
            Item.reads += 1
            return 0, 2

    items = [Found((at, at + 2), "time") for at in range(1, 41)]
    assert unread(items, [Item()] * 5) == items[1::2]
    assert Item.reads == 5


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("拿掉花蓮", "但保留 GeoJSON"),
        ("取消 2019 年", "但留著臺南"),
        ("更新日期不限", "但要 2021 年的"),
        ("不是 SHP", "但不要 CC BY"),
        ("SHP 不要", "但是 ODS 可以"),
        ("取消高雄", "但格式照舊"),
        ("取消臺北", "但林務署發布的"),
        ("林務署發布的", "但取消臺北"),
        ("不要 2019 年", "但臺北也可以"),
        ("不要 ZIP", " 但其他格式都行"),
        ("remove Hualien", " but keep GeoJSON"),
        ("clear 2018", " but add .zip"),
        ("only SHP files", " but no KML"),
    ],
)
def test_but_ends_a_clause_as_a_comma_does(first, second):
    def cues(query):
        return [(field, *rest) for field, _, *rest in read(query)]

    assert cues(first + second) == cues(f"{first},{second}")


@pytest.mark.parametrize(
    ("query", "cue"),
    [
        ("2019 年不但有水質，還有雨量", ""),
        ("ODS 非但沒有，SHP 也沒有", "unclear_refusal"),
        ("拿掉花蓮的但丁特展", ""),
        ("取消 2019 年的但澤港照片", ""),
        ("取消臺南但馬牛肉展", ""),
        ("drop the Hualien butterfly count", "exclude"),
        ("remove 2019 all-but-one tests", "exclude"),
    ],
)
def test_a_longer_word_with_but_in_it_is_not_cut(query, cue):
    assert read(query)[0][-1] == cue


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("臺北不但有 PDF，還有 CSV", ["", "", "added"]),
        ("還有 CSV，臺北不但有 PDF", ["added", "", ""]),
    ],
)
def test_not_only_refuses_nothing(query, cues):
    assert [cue for *_, cue in read(query)] == cues
    before, after = with_breaks(query).split("PDF")
    assert not nearby_refusal(before, after, is_last=True)


@pytest.mark.parametrize(
    ("query", "names"),
    [
        ("不要但丁也不要莫內", ["但丁", "莫內"]),
        ("不要莫內也不要但丁", ["莫內", "但丁"]),
        ("海龜，不要照片但不要莫內", ["照片", "莫內"]),
        ("exclude photos but exclude maps", ["photos", "maps"]),
        ("不要水鳥的資料", ["水鳥"]),
        ("不要水鳥的照片", []),
    ],
)
def test_which_subjects_a_question_refuses(query, names):
    found = [query[slice(*span)] for span, _ in subject_refusals(query)]
    assert [name.strip() for name in found] == names


def test_a_quoted_title_beside_a_refused_place_ends_nothing():
    assert read("不要「愛但不說」臺北的")[-1][-1] == "exclude"


def test_a_refused_name_with_but_in_it_stays_refused():
    assert read("不要但丁 2019 年的展覽") == read("不要莫內 2019 年的展覽")


def test_an_english_publisher_ends_before_but():
    query = "published by Water Bureau but keep Taipei"
    found = read_mentions(query, publisher_labels=["Water Bureau"])
    assert [(item.field, item.cue) for item in found] == [
        ("publisher", ""),
        ("place", "keep"),
    ]


def test_a_publisher_after_but_is_noticed_without_a_comma():
    found = read("拿掉 2019 年但只要林務署發布的")
    assert [(field, text) for field, text, *_ in found] == [
        ("time", "2019 年"),
        ("other", "只要林務署發布"),
    ]


def test_each_publishing_verb_looks_up_its_words_once():
    class Names(dict):
        lookups = 0

        def __contains__(self, name):
            Names.lookups += 1
            return super().__contains__(name)

        def get(self, name, default=None):
            Names.lookups += 1
            return super().get(name, default)

    names = Names({"中央氣象署": ("中央氣象署",)})
    query = "想要 發布 " * 80
    assert all(
        item.field != "publisher"
        for item in read_mentions(query, publisher_names=names)
    )
    assert 0 < Names.lookups <= 80 * len(query)


@pytest.mark.parametrize(
    "query",
    [
        "Air quality near Taipei in 2021",
        "Air quality near Taipei in 2021 for schools",
        "Rainfall around Taipei City in CSV",
        "Tides nearest to Taipei in PDF",
    ],
)
def test_near_ends_at_the_place_before_another_filter(query):
    place, other = read_mentions(query, CLOCK)
    assert place.values == ("county:63000",)
    assert place.cue == "nearby"
    assert other.field in {"time", "formats"}
