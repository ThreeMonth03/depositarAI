"""Test which publishers a message names, and where their names end."""

import re

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mention_parts import conditions_of
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.publishers import names_from_labels
from tests.api.conversation.fixtures.mentions import CLOCK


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
        # It gets one if the message also refuses it.
        ("Moon Lab history, not from Moon Lab", ["Moon Lab"] * 2),
        ("不要海星研究所的，找海星研究所的歷史", ["海星研究所"] * 2),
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


@pytest.mark.parametrize("space", ["", " "])
def test_a_licence_ends_before_a_publisher_phrase(space):
    """The last word of CC BY can also introduce a publisher."""
    query = f"CC BY{space}由海星研究所提供"
    found = read_mentions(query, publisher_labels=PUBLISHERS)
    assert [item.text for item in found] == ["CC BY", "由海星研究所提供"]


def test_words_of_publishing_without_a_publisher_give_no_notice():
    assert read_mentions("paintings not by hand") == ()
    # The verb says when, or its publisher starts with a place.
    for query, field, text in (
        ("2020年發布的雨量", "time", "2020年"),
        ("中和區公所發布的公告", "place", "中和區"),
    ):
        (item,) = read_mentions(query)
        assert (item.field, item.text) == (field, text)


def test_a_lift_inside_a_publisher_is_part_of_its_name():
    title = "不分地區研究所"
    for query in (title, f"{title}發布的雨量"):
        (item,) = read_mentions(query, publisher_labels=[title])
        assert item.field == "publisher" and item.values == (title,)
    query = f"{title}，地區不限"
    publisher, place = read_mentions(query, publisher_labels=[title])
    assert publisher.values == (title,)
    assert (place.field, place.text, place.cue) == ("place", "地區不限", "any")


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


@pytest.mark.parametrize(
    ("query", "places"),
    [
        ("宜蘭縣漁會在宜蘭縣的調查", [("宜蘭縣", "")]),
        ("宜蘭縣漁會在宜蘭縣以外的調查", [("宜蘭縣", "exclude")]),
        ("tides by Tainan Lab in Tainan", [("Tainan", "")]),
        ("tides by Tainan Lab or Moon Lab in Tainan", [("Tainan", "")]),
        # Each copy of the title has the place, and nothing else does.
        ("宜蘭縣漁會的調查，只要宜蘭縣漁會", []),
        ("tides by Tainan Lab, Tainan Lab only", []),
    ],
)
def test_a_place_beside_a_title_with_its_name_gets_a_number(query, places):
    titles = ["宜蘭縣漁會", "Tainan Lab", "Moon Lab"]
    publisher, *rest = read_mentions(query, publisher_labels=titles)
    assert publisher.field == "publisher"
    assert [(item.text, item.cue) for item in rest] == places
    for item in rest:
        assert item.span[0] == query.rindex(item.text)


def test_an_unassigned_name_is_no_filter_even_beside_a_refusal():
    found = read_mentions(
        "Moon Lab history, not from Moon Lab", publisher_labels=["Moon Lab"]
    )
    assert conditions_of(found, {"2": "exclude"}) == (
        (found[1],),
        {"1": "exclude"},
    )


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


@pytest.mark.parametrize("joined", [" and ", ", and "])
def test_only_a_format_is_no_second_publisher(joined):
    found = read_mentions(
        f"rain published by Bay Lab{joined}CSV only",
        publisher_labels=["Bay Lab"],
    )
    assert [(item.field, item.values) for item in found] == [
        ("publisher", ("Bay Lab",)),
        ("formats", ("CSV",)),
    ]
    # The second publisher can begin like a format.
    (item,) = read_mentions(
        f"rain published by Bay Lab{joined}CSV Lab only",
        publisher_labels=["Bay Lab"],
    )
    assert item.field == "other"


@pytest.mark.parametrize(
    ("publishers", "rest"),
    [
        ("Bay Lab and CSV only, not by East Lab", [("East Lab",)]),
        ("Bay Lab and East Lab and CSV only", []),
        ("Bay Lab or East Lab and CSV only", []),
    ],
)
def test_a_list_with_a_format_stays_one_phrase_with_two_publishers(
    publishers, rest
):
    found = read_mentions(
        f"rain published by {publishers}",
        publisher_labels=["Bay Lab", "East Lab"],
    )
    assert [(item.field, item.values) for item in found] == [
        ("other", ()),
        *(("publisher", values) for values in rest),
    ]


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
