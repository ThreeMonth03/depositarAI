"""A place in the question can be both a condition and a search word."""

import json

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import read_reply
from depositarai.api.conversation.turn.mention_parts import numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState
from tests.support.dataset_fixtures import searched_as_text


@pytest.mark.parametrize(
    ("chinese", "english", "area", "notice"),
    [
        (
            ("澄清湖附近的水質", "水質", "澄清湖"),
            (
                "water quality near Chengcing Lake",
                "water quality",
                "Chengcing Lake",
            ),
            "near:64000180",
            (),
        ),
        (
            ("日月潭附近的藻類", "藻類", "日月潭"),
            ("algae near Sun Moon Lake", "algae", "Sun Moon Lake"),
            "near:10008090",
            (),
        ),
        (
            ("石門水庫附近的水位", "水位", "石門水庫"),
            (
                "water levels near Shimen Reservoir",
                "water levels",
                "Shimen Reservoir",
            ),
            "near:68000030",
            (),
        ),
        (
            ("翡翠水庫附近的雨量", "雨量", "翡翠水庫"),
            ("rainfall near Feicui Reservoir", "rainfall", "Feicui Reservoir"),
            "near:65000190",
            (),
        ),
        (
            ("烏山頭水庫附近的鳥類", "鳥類", "烏山頭水庫"),
            ("birds near Wushantou Reservoir", "birds", "Wushantou Reservoir"),
            "near:67000100",
            (),
        ),
        (
            ("南化水庫附近的魚類", "魚類", "南化水庫"),
            ("fish near Nanhua Reservoir", "fish", "Nanhua Reservoir"),
            "near:67000250",
            (),
        ),
        (
            ("古崗湖附近的水溫", "水溫", "古崗湖"),
            (
                "water temperature near Gugang Lake",
                "water temperature",
                "Gugang Lake",
            ),
            "near:09020010",
            (),
        ),
        (
            ("大漢溪附近的植物", "植物", "大漢溪"),
            ("plants near Dahan River", "plants", "Dahan River"),
            None,
            "searched_as_text",
        ),
        (
            ("南勢溪附近的魚類", "魚類", "南勢溪"),
            ("fish near Nanshi River", "fish", "Nanshi River"),
            None,
            "searched_as_text",
        ),
        (
            ("南崁溪附近的污染", "污染", "南崁溪"),
            ("pollution near Nankan River", "pollution", "Nankan River"),
            None,
            "searched_as_text",
        ),
        (
            ("淡水河附近的潮汐", "潮汐", "淡水河"),
            ("tides near Tamsui River", "tides", "Tamsui River"),
            None,
            "searched_as_text",
        ),
        (
            ("嘉明湖附近的步道", "步道", "嘉明湖"),
            ("trails near Chiaming Lake", "trails", "Chiaming Lake"),
            None,
            "searched_as_text",
        ),
        (
            ("七家灣溪附近的水溫", "水溫", "七家灣溪"),
            (
                "water temperature near Cijiawan River",
                "water temperature",
                "Cijiawan River",
            ),
            None,
            "searched_as_text",
        ),
        (
            ("高雄車站附近的噪音", "噪音", "高雄車站"),
            ("noise near Kaohsiung Station", "noise", "Kaohsiung Station"),
            "prefer:64000",
            (),
        ),
        (
            ("高雄港附近的船班", "船班", "高雄港"),
            ("ferries near Kaohsiung Harbor", "ferries", "Kaohsiung Harbor"),
            "prefer:64000",
            (),
        ),
        (
            ("臺南大學附近的交通", "交通", "臺南大學"),
            ("traffic near Tainan University", "traffic", "Tainan University"),
            "prefer:67000",
            (),
        ),
        (
            ("臺中港附近的風速", "風速", "臺中港"),
            (
                "wind speed near Taichung Harbor",
                "wind speed",
                "Taichung Harbor",
            ),
            "prefer:66000",
            (),
        ),
        (
            ("基隆港附近的浪高", "浪高", "基隆港"),
            (
                "wave heights near Keelung Harbor",
                "wave heights",
                "Keelung Harbor",
            ),
            "prefer:10017",
            (),
        ),
        (
            ("花蓮車站附近的旅客", "旅客", "花蓮車站"),
            (
                "passengers near Hualien Station",
                "passengers",
                "Hualien Station",
            ),
            "prefer:10015",
            (),
        ),
        (
            ("桃園車站附近的人流", "人流", "桃園車站"),
            (
                "foot traffic near Taoyuan Station",
                "foot traffic",
                "Taoyuan Station",
            ),
            "prefer:68000",
            (),
        ),
        (
            ("宜蘭大學附近的空氣品質", "空氣品質", "宜蘭大學"),
            (
                "air quality near Yilan University",
                "air quality",
                "Yilan University",
            ),
            "prefer:10002",
            (),
        ),
        (
            ("新竹市中山公園的植物", "植物", "中山公園"),
            ("plants in 中山公園 in Hsinchu City", "plants", "中山公園"),
            "prefer:10018",
            (),
        ),
        (
            ("基隆市中正公園的步道", "步道", "中正公園"),
            ("trails in 中正公園 in Keelung City", "trails", "中正公園"),
            "prefer:10017",
            (),
        ),
        (
            ("臺北市三民公園的鳥類", "鳥類", "三民公園"),
            ("birds in 三民公園 in Taipei City", "birds", "三民公園"),
            "prefer:63000",
            (),
        ),
        (
            ("屏東縣介壽公園的樹木", "樹木", "介壽公園"),
            ("trees in 介壽公園 in Pingtung County", "trees", "介壽公園"),
            "prefer:10013",
            (),
        ),
        (
            ("嘉義市中正公園的昆蟲", "昆蟲", "中正公園"),
            ("insects in 中正公園 in Chiayi City", "insects", "中正公園"),
            "prefer:10020020",
            (),
        ),
        (
            ("桃園市三民公園的植物", "植物", "三民公園"),
            ("plants in 三民公園 in Taoyuan City", "plants", "三民公園"),
            "prefer:68000010",
            (),
        ),
        (
            ("宜蘭縣中山公園附近的樹木", "樹木", "中山公園"),
            ("trees near 中山公園 in Yilan County", "trees", "中山公園"),
            "near:10002020",
            (),
        ),
        (
            ("桃園市中正公園附近的步道", "步道", "中正公園"),
            ("trails near 中正公園 in Taoyuan City", "trails", "中正公園"),
            None,
            ("68000010", "68000030"),
        ),
        (
            ("新北市中山公園的鳥類", "鳥類", "中山公園"),
            ("birds in 中山公園 in New Taipei City", "birds", "中山公園"),
            None,
            ("65000010", "65000070"),
        ),
        (
            ("橋梁附近的流量", "流量", "橋梁"),
            ("flow near bridges", "flow", "bridges"),
            None,
            (),
        ),
        (
            ("學校附近的空氣品質", "空氣品質", "學校"),
            ("air quality near schools", "air quality", "schools"),
            None,
            (),
        ),
        (
            ("醫院附近的噪音", "噪音", "醫院"),
            ("noise near hospitals", "noise", "hospitals"),
            None,
            (),
        ),
        (
            ("農場附近的土壤", "土壤", "農場"),
            ("soil near farms", "soil", "farms"),
            None,
            (),
        ),
        (
            ("工廠附近的污染", "污染", "工廠"),
            ("pollution near factories", "pollution", "factories"),
            None,
            (),
        ),
        (
            ("板橋附近的降雨", "降雨", ""),
            ("rainfall near Banqiao", "rainfall", ""),
            "near:65000010",
            (),
        ),
        (
            ("臺南市附近的溫度", "溫度", ""),
            ("temperature near Tainan City", "temperature", ""),
            "near:67000",
            (),
        ),
        (
            ("新北市板橋區附近的噪音", "噪音", ""),
            ("noise near 板橋區", "noise", ""),
            "near:65000010",
            (),
        ),
        (
            ("臺南市安平區附近的潮汐", "潮汐", ""),
            ("tides near 安平區", "tides", ""),
            "near:67000360",
            (),
        ),
        (
            ("淡水區附近的水質", "水質", ""),
            ("water quality near Tamsui District", "water quality", ""),
            "near:65000100",
            (),
        ),
    ],
)
@pytest.mark.parametrize("copied", [False, True])
@pytest.mark.parametrize("language", ["Chinese", "English"])
def test_nearby_in_both_languages(
    chinese, english, area, notice, language, copied
):
    query, subject, anchor = chinese if language == "Chinese" else english
    state = SearchState()
    mentions = read_mentions(query)
    roles = {
        key: "topic" if item.cue == "topic" else "include"
        for key, item in numbered(mentions).items()
    }
    # The planner may give back just the subject, or copy the question.
    topic = query if copied else subject
    raw = {"topic": topic, "kind": "new_search", "roles": roles}
    reply = read_reply(json.dumps(raw), query, state, mentions, {})
    result = apply_roles(state, mentions, reply.roles, reply.topic, reply.kind)
    assert result.state.place == area
    words = result.state.topic.split()
    assert sorted(words) == sorted(f"{subject} {anchor}".split())
    if isinstance(notice, tuple) and notice:
        near = "附近" in query or "near " in query
        areas = [f"{'near' if near else 'prefer'}:{code}" for code in notice]
        assert_choice(result, anchor, areas)
    else:
        assert not result.state.place_choices
        expected = (searched_as_text(anchor),) if notice else ()
        assert result.notices == expected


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
