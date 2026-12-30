"""A place in the question can be both a condition and a search word."""

import pytest

from depositarai.api.conversation.places.matching import resolve_area
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mention_parts import numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState
from tests.support.dataset_fixtures import searched_as_text

from .ask.fixtures import commit_reply

LANDMARKS = [
    ("澄清湖", "Chengcing Lake", "水質", "water quality", "near:64000180"),
    ("日月潭", "Sun Moon Lake", "藻類", "algae", "near:10008090"),
    ("石門水庫", "Shimen Reservoir", "水位", "water levels", "near:68000030"),
    ("翡翠水庫", "Feicui Reservoir", "雨量", "rainfall", "near:65000190"),
    ("烏山頭水庫", "Wushantou Reservoir", "鳥類", "birds", "near:67000100"),
    ("南化水庫", "Nanhua Reservoir", "魚類", "fish", "near:67000250"),
    ("古崗湖", "Gugang Lake", "水溫", "water temperature", "near:09020010"),
    # Of these, the table knows only the city.
    ("高雄車站", "Kaohsiung Station", "噪音", "noise", "prefer:64000"),
    ("高雄港", "Kaohsiung Harbor", "船班", "ferries", "prefer:64000"),
    ("臺南大學", "Tainan University", "交通", "traffic", "prefer:67000"),
    ("臺中港", "Taichung Harbor", "風速", "wind speed", "prefer:66000"),
    ("基隆港", "Keelung Harbor", "浪高", "wave heights", "prefer:10017"),
    ("花蓮車站", "Hualien Station", "旅客", "passengers", "prefer:10015"),
    ("桃園車站", "Taoyuan Station", "人流", "foot traffic", "prefer:68000"),
    (
        "宜蘭大學",
        "Yilan University",
        "空氣品質",
        "air quality",
        "prefer:10002",
    ),
]
UNKNOWN_WATERS = [
    ("大漢溪", "Dahan River", "植物", "plants"),
    ("南勢溪", "Nanshi River", "魚類", "fish"),
    ("南崁溪", "Nankan River", "污染", "pollution"),
    ("淡水河", "Tamsui River", "潮汐", "tides"),
    ("嘉明湖", "Chiaming Lake", "步道", "trails"),
    ("七家灣溪", "Cijiawan River", "水溫", "water temperature"),
]
KINDS_OF_PLACES = [
    ("橋梁", "bridges", "流量", "flow"),
    ("學校", "schools", "空氣品質", "air quality"),
    ("醫院", "hospitals", "噪音", "noise"),
    ("農場", "farms", "土壤", "soil"),
    ("工廠", "factories", "污染", "pollution"),
]


def near(places):
    """Ask for the subject near each place, in Chinese and in English."""
    questions = []
    for name, english_name, subject, english_subject, *area in places:
        questions.append((f"{name}附近的{subject}", subject, name, *area))
        query = f"{english_subject} near {english_name}"
        questions.append((query, english_subject, english_name, *area))
    return questions


# The planner may give back just the subject, or copy the question.
both_replies = pytest.mark.parametrize(
    "copied", [False, True], ids=["subject", "question"]
)


def first_search(query, subject, copied):
    """Apply the reply of the planner to the first question of a visitor."""
    roles = {
        key: "topic" if item.cue == "topic" else "include"
        for key, item in numbered(read_mentions(query)).items()
    }
    topic = query if copied else subject
    return commit_reply(
        query, SearchState(), kind="new_search", topic=topic, roles=roles
    )


def assert_searched_words(result, *phrases):
    words = result.state.topic.split()
    assert sorted(words) == sorted(" ".join(phrases).split())


@both_replies
@pytest.mark.parametrize(("query", "subject", "name", "area"), near(LANDMARKS))
def test_a_landmark_gives_the_area_and_stays_a_search_word(
    query, subject, name, area, copied
):
    result = first_search(query, subject, copied)
    assert result.state.place == area
    assert_searched_words(result, subject, name)
    assert not result.state.place_choices
    assert result.notices == ()


@both_replies
@pytest.mark.parametrize(("query", "subject", "name"), near(UNKNOWN_WATERS))
def test_an_unknown_place_is_only_a_search_word(query, subject, name, copied):
    result = first_search(query, subject, copied)
    assert result.state.place is None
    assert_searched_words(result, subject, name)
    assert not result.state.place_choices
    assert result.notices == (searched_as_text(name),)


@both_replies
@pytest.mark.parametrize(("query", "subject", "noun"), near(KINDS_OF_PLACES))
def test_a_kind_of_place_is_a_search_word_without_a_notice(
    query, subject, noun, copied
):
    result = first_search(query, subject, copied)
    assert result.state.place is None
    assert_searched_words(result, subject, noun)
    assert not result.state.place_choices
    assert result.notices == ()


@both_replies
@pytest.mark.parametrize(
    ("query", "subject", "area"),
    [
        ("板橋附近的降雨", "降雨", "near:65000010"),
        ("rainfall near Banqiao", "rainfall", "near:65000010"),
        ("臺南市附近的溫度", "溫度", "near:67000"),
        ("temperature near Tainan City", "temperature", "near:67000"),
        ("新北市板橋區附近的噪音", "噪音", "near:65000010"),
        ("noise near 板橋區", "noise", "near:65000010"),
        ("臺南市安平區附近的潮汐", "潮汐", "near:67000360"),
        ("tides near 安平區", "tides", "near:67000360"),
        ("淡水區附近的水質", "水質", "near:65000100"),
        (
            "water quality near Tamsui District",
            "water quality",
            "near:65000100",
        ),
    ],
)
def test_a_city_or_district_is_no_search_word(query, subject, area, copied):
    result = first_search(query, subject, copied)
    assert result.state.place == area
    assert_searched_words(result, subject)
    assert not result.state.place_choices
    assert result.notices == ()


def test_an_unreadable_coordinate_does_not_select_the_whole_city():
    area, omission, _ = resolve_area("coordinates 200, 300 in Taipei City")
    assert area is None and omission


def test_not_near_excludes_both_cities():
    mentions = read_mentions("rain not near Taipei City or Tainan City")
    assert [item.cue for item in mentions] == ["exclude", "exclude"]


@both_replies
@pytest.mark.parametrize("role", ["include", "near"])
@pytest.mark.parametrize(
    "place",
    [
        "near 25.05, 121.5",
        "around (121.5, 25.05)",
        "near 25.05, 121.5.",
        "25.05, 121.5 附近",
    ],
)
def test_near_a_coordinate_uses_its_district(place, role, copied):
    result = commit_reply(
        query := f"stations {place}",
        SearchState(),
        kind="new_search",
        topic=query if copied else "stations",
        roles={"1": role},
    )
    assert result.state.place == "near:65000020"
    assert result.state.topic.rstrip(" .") == "stations"
    assert result.notices == ()


@pytest.mark.parametrize(
    ("places", "names"),
    [
        ("25.05, 121.5 or 22.6, 120.3", ["25.05, 121.5", "22.6, 120.3"]),
        (
            "25.05, 121.5 but not near 22.6, 120.3",
            ["25.05, 121.5", "22.6, 120.3"],
        ),
        ("24, 121", ["near 24"]),
        ("24.1, 121", ["near 24"]),
        ("24, 121.5", ["near 24"]),
    ],
)
def test_two_points_or_whole_numbers_are_no_area(places, names):
    result = first_search(f"rain near {places}", "rain", copied=False)
    assert result.state.place is None
    assert all(name in result.notices[0] for name in names)


@both_replies
@pytest.mark.parametrize(
    ("query", "subject", "park", "area"),
    [
        ("新竹市中山公園的植物", "植物", "中山公園", "prefer:10018"),
        (
            "plants in 中山公園 in Hsinchu City",
            "plants",
            "中山公園",
            "prefer:10018",
        ),
        ("基隆市中正公園的步道", "步道", "中正公園", "prefer:10017"),
        (
            "trails in 中正公園 in Keelung City",
            "trails",
            "中正公園",
            "prefer:10017",
        ),
        ("臺北市三民公園的鳥類", "鳥類", "三民公園", "prefer:63000"),
        (
            "birds in 三民公園 in Taipei City",
            "birds",
            "三民公園",
            "prefer:63000",
        ),
        ("屏東縣介壽公園的樹木", "樹木", "介壽公園", "prefer:10013"),
        (
            "trees in 介壽公園 in Pingtung County",
            "trees",
            "介壽公園",
            "prefer:10013",
        ),
        ("嘉義市中正公園的昆蟲", "昆蟲", "中正公園", "prefer:10020020"),
        (
            "insects in 中正公園 in Chiayi City",
            "insects",
            "中正公園",
            "prefer:10020020",
        ),
        ("桃園市三民公園的植物", "植物", "三民公園", "prefer:68000010"),
        (
            "plants in 三民公園 in Taoyuan City",
            "plants",
            "三民公園",
            "prefer:68000010",
        ),
        ("宜蘭縣中山公園附近的樹木", "樹木", "中山公園", "near:10002020"),
        (
            "water quality near Sun Moon Lake in Nantou County",
            "water quality",
            "Sun Moon Lake",
            "near:10008090",
        ),
        ("南投縣日月潭附近的水質", "水質", "日月潭", "near:10008090"),
        (
            "trees near 中山公園 in Yilan County",
            "trees",
            "中山公園",
            "near:10002020",
        ),
    ],
)
def test_the_city_says_which_park_is_meant(query, subject, park, area, copied):
    result = first_search(query, subject, copied)
    assert result.state.place == area
    assert_searched_words(result, subject, park)
    assert not result.state.place_choices
    assert result.notices == ()


@both_replies
@pytest.mark.parametrize(
    ("village", "area"),
    [("新竹圍仔", "prefer:10020020"), ("新竹圍仔腳", "prefer:65000010")],
)
def test_a_village_can_begin_with_the_name_of_a_county(village, area, copied):
    result = first_search(f"{village}的河川", "河川", copied)
    assert result.state.place == area
    assert_searched_words(result, "河川", village)
    assert not result.state.place_choices
    assert result.notices == ()


@pytest.mark.parametrize(
    "query",
    [
        "stations near coordinates 25.05, 121.5 and 24.15, 120.67",
        "stations near coordinates 24.15, 120.67 and 25.05, 121.5.",
        "座標 25.05, 121.5 和 24.15, 120.67 附近的測站",
    ],
)
def test_a_neighbourhood_of_two_points_is_only_search_text(query):
    result = commit_reply(
        query,
        SearchState(),
        kind="new_search",
        topic="測站",
        roles={"1": "near"},
    )
    assert result.state.place is None
    assert "25.05, 121.5" in result.notices[0]
    assert "24.15, 120.67" in result.notices[0]


@pytest.mark.parametrize(
    "query", ["新竹和新竹圍仔的水質", "新竹圍仔與新竹圍仔腳的水質"]
)
def test_a_second_hsinchu_keeps_the_question_which_one(query):
    result = first_search(query, "水質", copied=False)
    assert result.state.place is None
    assert [*result.state.place_choices] == ["新竹"]


@pytest.mark.parametrize(
    ("query", "names"),
    [
        ("北部和中部的水質", ["北部", "中部"]),
        ("臺北新都市計畫", ["臺北"]),
    ],
)
def test_a_clear_place_is_no_part_of_a_village(query, names):
    # 北部和中部 is a village in Yunlin, and 臺北新都 one in Taoyuan.
    assert [item.text for item in read_mentions(query)] == names


@both_replies
@pytest.mark.parametrize(
    ("query", "subject", "park", "areas"),
    [
        (
            "桃園市中正公園附近的步道",
            "步道",
            "中正公園",
            ["near:68000010", "near:68000030"],
        ),
        (
            "trails near 中正公園 in Taoyuan City",
            "trails",
            "中正公園",
            ["near:68000010", "near:68000030"],
        ),
        (
            "新北市中山公園的鳥類",
            "鳥類",
            "中山公園",
            ["prefer:65000010", "prefer:65000070"],
        ),
        (
            "birds in 中山公園 in New Taipei City",
            "birds",
            "中山公園",
            ["prefer:65000010", "prefer:65000070"],
        ),
    ],
)
def test_the_visitor_chooses_between_two_parks_of_one_city(
    query, subject, park, areas, copied
):
    result = first_search(query, subject, copied)
    assert result.state.place is None
    assert_searched_words(result, subject, park)
    assert_choice(result, park, areas)


def assert_choice(result, name, areas):
    """The visitor can choose between the places that have this name."""
    (notice,) = result.notices
    (detail,) = notice.items
    assert detail["code"] == "ambiguous_place"
    codes = [area.partition(":")[2] for area in areas]
    assert detail["params"]["codes"] == codes
    ((offered, choice),) = result.state.place_choices.items()
    assert (offered, choice.areas) == (name, areas)


@pytest.mark.parametrize(
    ("query", "name", "subject", "area"),
    [
        ("青石湖附近的水溫", "青石湖", "水溫", None),
        ("新店溪附近的水質", "新店溪", "水質", None),
        ("找學校附近的步道", "學校", "步道", None),
        ("trails near the river", "the river", "trails", None),
        (
            "plants in Zhongshan Park in Hsinchu City",
            "Zhongshan Park",
            "plants",
            "prefer:10018",
        ),
        ("新竹市青石湖附近的水溫", "青石湖", "水溫", "prefer:10018"),
        ("只看日月潭附近的水溫", "日月潭", "水溫", "near:10008090"),
        ("想知道大甲溪附近的水質", "大甲溪", "水質", None),
        (
            "schools near Taipei Main Station",
            "Taipei Main Station",
            "schools",
            "prefer:63000",
        ),
        (
            "noise near Kaohsiung Station",
            "Kaohsiung Station",
            "noise",
            "prefer:64000",
        ),
        (
            "schools near Tamsui River in New Taipei City",
            "Tamsui River",
            "schools",
            "prefer:65000",
        ),
        ("那臺中車站附近的步道", "臺中車站", "步道", "prefer:66000"),
        ("新竹市和平公園附近的樹木", "和平公園", "樹木", "prefer:10018"),
        # The table knows only a 森林公園 in Taichung.
        (
            "臺北市大安森林公園附近的樹木",
            "大安森林公園",
            "樹木",
            "prefer:63000",
        ),
    ],
)
def test_nearby_with_a_short_planner_topic(query, name, subject, area):
    mentions = read_mentions(query)
    roles = {
        key: "topic" if item.cue == "topic" else "near"
        for key, item in numbered(mentions).items()
    }
    result = apply_roles(SearchState(), mentions, roles, subject, "new_search")
    assert result.state.place == area
    assert result.state.topic == f"{name} {subject}"
    assert not result.state.place_choices
    if mentions[0].field == "place" and not area:
        assert result.notices == (searched_as_text(name),)
    else:
        assert result.notices == ()


def test_a_city_after_a_comma_stays_beside_an_unknown_place():
    mentions = read_mentions("water quality near Dahan River, New Taipei City")
    river, city = numbered(mentions)
    roles = {river: "near", city: "include"}
    result = apply_roles(
        SearchState(), mentions, roles, "water quality", "new_search"
    )
    assert result.state.place == "prefer:65000"
    assert result.state.topic == "Dahan River water quality"


def test_a_quotation_inside_the_name_leaves_the_words_unread():
    """The name in the masked text isn't in the message."""
    (mention,) = read_mentions("水質「長 期」學校附近")
    assert (mention.text, mention.cue) == ("附近", "beside")


@pytest.mark.parametrize(
    ("query", "noun"),
    [("那學校附近的步道呢", "學校"), ("那座橋附近的步道", "橋")],
)
def test_a_noun_loses_the_word_that_points_at_it(query, noun):
    ((phrase, name),) = (
        (item.text, item.anchor.name) for item in read_mentions(query)
    )
    assert (phrase, name) == (f"{noun}附近", noun)


@pytest.mark.parametrize(
    ("query", "period"),
    [("近五年附近的水質", "近五年"), ("去年附近的水質", "去年")],
)
def test_a_date_before_nearby_is_no_place(query, period):
    mentions = read_mentions(query)
    assert [(item.field, item.text, item.cue) for item in mentions[1:]] == [
        ("place", "附近", "beside")
    ]
    assert mentions[0].text == period


@pytest.mark.parametrize(
    "query", ["高雄港和臺中港附近的船班", "臺南和高雄港附近的船班"]
)
def test_two_places_before_nearby_stay_search_words(query):
    mentions = read_mentions(query)
    roles = dict.fromkeys(numbered(mentions), "include")
    result = apply_roles(SearchState(), mentions, roles, query, "new_search")
    assert result.state.place is None
    assert result.state.topic == query
