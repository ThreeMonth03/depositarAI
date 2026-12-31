"""Check refusal wording and notices for exclusions that cannot apply."""

import pytest

from depositarai.api.conversation.commit import turn_notices
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mention_parts import Mention, numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.applied import (
    HUALIEN,
    IBIS,
    YILAN,
    omitted_labels,
    run,
)
from tests.api.conversation.fixtures.mentions import CLOCK


@pytest.mark.parametrize(
    ("query", "topic", "signs"),
    [
        ("水鳥 -海鷗", "水鳥", ["-海鷗"]),
        ("birds -gulls", "birds gulls", ["-gulls"]),
        ("migrat*", "migrat*", ["migrat*"]),
        ("birds OR gulls", "birds gulls", ["OR"]),
        ("birds -PDF", "birds", []),
        ("birds format:csv OR format:pdf", "birds", []),
        ("birds format:csv OR format:pdf -gulls", "birds", ["-gulls"]),
        (
            "birds OR gulls -ducks migrat*",
            "birds",
            ["OR", "-ducks", "migrat*"],
        ),
        ("birds or gulls", "birds gulls", []),
        ("PM2.5 -", "PM2.5", []),
        ("T-26 tide gauge", "T-26 tide gauge", []),
        ("2015-2018", "birds", []),
        ('"birds OR gulls -ducks migrat*"', "birds", []),
        ("「水鳥 -海鷗」", "水鳥", []),
    ],
)
def test_dropped_topic_signs_share_one_notice(query, topic, signs):
    state = SearchState()
    mentions = read_mentions(query)
    roles = {
        key: item.cue or "include" for key, item in numbered(mentions).items()
    }
    applied = apply_roles(state, mentions, roles, topic, "new_search")
    notices = turn_notices(query, state, mentions, applied)
    assert len(notices) == bool(signs)
    for sign in signs:
        assert sign in notices[0]


@pytest.mark.parametrize(
    ("query", "topic", "roles", "rejected"),
    [
        (
            "water quality but not groundwater",
            "water quality",
            [],
            ["groundwater"],
        ),
        ("綜合所得稅扣除額", "所得稅", [], []),
        ("故障排除紀錄", "故障", [], []),
        ("除夕外出人次", "人次", [], []),
        ("除濕機外銷統計", "外銷", [], []),
        ("要不要戴口罩民調", "口罩", [], []),
        ("不含農藥的蔬菜", "蔬菜", [], []),
        (
            "not Taipei City Government",
            "reports",
            [],
            ["Taipei City Government"],
        ),
        ("鳥類，除了海鷗以外", "鳥類", [], ["海鷗"]),
        ("outside air temperature", "air temperature", [], []),
        (
            "not for profit organizations",
            "organizations",
            [],
            [],
        ),
        ("whether or not it rained", "rain", [], []),
        ("I am not sure, something about birds", "birds", [], []),
        ("birds, but do not leave out gulls", "birds", [], []),
        ("Accidents Without Injuries", "accidents without injuries", [], []),
        ("birds, not 'Do not feed gulls'", "birds", [], []),
        ("不要《海洋，不要漁業》", "海洋", [], []),
        ("birds, not gulls", "birds NOT GULLS", [], []),
        ("birds, without PDF and gulls", "birds", ["exclude"], []),
        ("颱風資料，不要降雨", "颱風", [], ["降雨"]),
        ("鳥類，不要燕子、麻雀", "鳥類", [], ["燕子、麻雀"]),
        ("tides not from Bay Lab", "tides", ["exclude"], []),
        ("潮位，不要中央研究院的", "潮位", [], ["中央研究院"]),
        ("fish without PDF, excluding eels", "fish", ["exclude"], ["eels"]),
        ("魚類，不要 PDF，也不要鰻魚", "魚類", ["exclude"], ["鰻魚"]),
        ("birds except gulls, not ducks", "birds", [], ["ducks"]),
        ("birds but not gulls", "birds but not gulls", [], []),
        ("accidents without injuries", "accidents", [], []),
        (
            "accidents without injuries",
            "accidents without injuries",
            [],
            [],
        ),
        ("not only birds but also fish", "birds fish", [], []),
        ("除了降雨以外，也要風速", "降雨 風速", [], []),
        ("apart from rain, also wind", "rain wind", [], []),
        ("apart from rain also wind", "rain wind", [], []),
        ("not rain but wind", "wind", [], []),
        (
            "birds, except sparrows but including finches",
            "birds",
            [],
            ["sparrows"],
        ),
        ("鳥類，不要燕子，也要麻雀", "鳥類", [], ["燕子"]),
        ("birds, not gulls and not ducks", "birds", [], ["gulls", "ducks"]),
        ("birds, don't exclude gulls", "birds", [], []),
        ("鳥類，不要排除麻雀", "鳥類", [], []),
        ("鳥類，不要燕子也不要麻雀", "鳥類", [], ["燕子", "麻雀"]),
        ("birds not gulls, also ducks", "birds", [], []),
        ("鳥類，不要燕子了", "鳥類", [], []),
        ("tides, not Taipei", "tides", ["exclude"], []),
        ("潮位，不要 2020 年", "潮位", ["exclude"], ["excluded_period 2020"]),
        ("birds without PDF and CSV", "birds", ["exclude", "exclude"], []),
        (
            "without frogs and owls and CSV",
            "birds",
            ["exclude"],
            ["frogs and owls"],
        ),
        (
            "without frogs and owls but show birds",
            "birds",
            [],
            ["frogs and owls"],
        ),
        (
            "without frogs and owls, only birds",
            "birds",
            [],
            ["frogs and owls"],
        ),
        ("birds, not gulls, CSV only", "birds", ["only"], ["gulls"]),
        ('"birds except gulls"', "birds except gulls", [], []),
        ("找《颱風資料，不要降雨》", "颱風資料", [], []),
        ("非營利組織", "非營利組織", [], []),
        ("birds without PDF", "birds", ["exclude"], []),
        ("Nova 5.0, not 4.2 builds", "Nova 5.0", [], []),
        ("Nova 5.0, not 4.x builds, not manuals", "Nova 5.0", [], ["manuals"]),
        ("鳥類，不要 CSV 了", "鳥類", ["exclude"], []),
        ("tides not published by Bay Lab", "tides", ["exclude"], []),
        ("潮位，不要臺南市政府發布的", "潮位", ["exclude"], []),
    ],
)
def test_only_written_unapplied_exclusions(query, topic, roles, rejected):
    state, publishers = SearchState(), ["Bay Lab", "臺南市政府"]
    mentions = read_mentions(query, CLOCK, publisher_labels=publishers)
    assert len(mentions) == len(roles)
    plan = {str(n): role for n, role in enumerate(roles, 1)}
    applied = apply_roles(state, mentions, plan, topic, "new_search")
    left_out = getattr(applied.state.publisher, "exclude", [])
    assert left_out == [name for name in publishers if name in query]
    notices = turn_notices(query, state, mentions, applied)
    assert omitted_labels(notices) == rejected


@pytest.mark.parametrize(
    "query",
    [
        "除了台北以外，也要高雄",
        "除了 2020 年以外，也要 2021 年",
        "apart from Taipei, also Hualien",
    ],
)
def test_an_addition_does_not_reject_the_first_condition(query):
    mentions = read_mentions(query, CLOCK)
    assert len(mentions) == 2
    assert mentions[0].cue != "exclude"


@pytest.mark.parametrize(
    ("query", "field", "value", "name"),
    [
        ("不要台北", "place", "county:63000", "台北"),
        ("不要 2020 年", "time", {"start": "2020", "end": "2020"}, "2020 年"),
    ],
)
def test_rejected_limit_can_come_back(query, field, value, name):
    applied = run(query, ["exclude"], state={"topic": "潮位", field: value})
    assert getattr(applied.state, field) is None
    assert applied.placed == {"1": "ended"}
    (notice,) = applied.notices
    assert notice.items[0]["params"] == {
        "labels": [{"kind": "excluded", "value": name}],
        "explanation": "unsupported",
    }
    assert f"已移除「{name}」的限制" in notice
    assert f"仍可能包含「{name}」" in notice


def test_a_correction_replaces_the_refused_topic():
    query = "I meant butterflies, not waterbirds"
    state = SearchState(topic="waterbirds")
    applied = apply_roles(state, (), {}, "butterflies", "new_search")
    assert not turn_notices(query, state, (), applied)


@pytest.mark.parametrize(
    ("before", "query", "after", "rejected"),
    [
        ("birds, frogs, owls", "without the frog list", "birds, owls", []),
        # Both places end in 地, and only one of them is gone.
        ("候鳥的停棲地和繁殖地", "不要繁殖地的", "候鳥的停棲地", []),
        ("河川、湖泊和水庫", "不要湖泊或水庫", "河川", []),
        ("珊瑚和海龜", "不要珊瑚，不要海豚", "海龜", ["海豚"]),
        # Nobody ever looked for reservoirs.
        (
            "river and lake water",
            "only rivers, not lakes or reservoirs",
            "river water",
            ["lakes or reservoirs"],
        ),
        ("河川和湖泊水質", "不要湖泊或水庫", "河川水質", ["湖泊或水庫"]),
        # Frost is no other form of frogs.
        (
            "frogs and birds",
            "without frogs or frost",
            "birds",
            ["frogs or frost"],
        ),
        ("frogs and birds", "without the frog", "birds", []),
        (
            "frogs, birds, owls",
            "without frogs and birds",
            "birds, owls",
            ["frogs and birds"],
        ),
        ("frogs, birds, owls", "without frogs and birds", "owls", []),
        (
            "frogs, birds, owls",
            "without frogs AND birds AND owls",
            "owls",
            ["frogs AND birds AND owls"],
        ),
        ("frogs and birds", "without statistics", "birds", ["statistics"]),
        ("珊瑚、魚和海龜", "不要珊瑚或魚", "魚和海龜", ["珊瑚或魚"]),
        ("珊瑚、魚類和海龜", "不要珊瑚或魚", "海龜", []),
        # The words of two languages can't be compared.
        (
            "river and lake water",
            "only rivers, 不要預估的",
            "river water",
            ["預估"],
        ),
        (
            "河川和湖泊水質",
            "只看河川，without estimates",
            "河川水質",
            ["estimates"],
        ),
        # The planner keeps the wrong part, or everything.
        ("珊瑚和海龜", "不要珊瑚的", "珊瑚", ["珊瑚"]),
        ("珊瑚和海龜", "不要珊瑚的", "珊瑚和海龜", ["珊瑚"]),
    ],
)
def test_only_a_refusal_that_left_the_subject_needs_no_notice(
    before, query, after, rejected
):
    state = SearchState(topic=before)
    applied = apply_roles(state, (), {}, after, "refine")
    assert applied.state.topic == after
    notices = turn_notices(query, state, (), applied)
    assert omitted_labels(notices) == rejected


@pytest.mark.parametrize(
    ("query", "role", "expected"),
    [
        ("without gulls and terns in Taipei", "include", ["gulls and terns"]),
        ("without gulls and terns as CSV", "exclude", ["gulls and terns"]),
        (
            "without gulls and terns in 2020",
            "exclude",
            ["2020", "gulls and terns"],
        ),
        ("without gulls and terns near Tainan", "near", ["gulls and terns"]),
        (
            "without gulls and terns at the end of 2018",
            "exclude",
            ["2018", "gulls and terns"],
        ),
        (
            "without gulls and terns under CC BY",
            "exclude",
            ["licence CC BY", "gulls and terns"],
        ),
        ("without gulls and terns and CSV", "exclude", ["gulls and terns"]),
        ("without gulls and CSV", "exclude", []),
        ("without gulls and show terns in Taipei", "include", []),
    ],
)
def test_a_condition_after_a_refusal_keeps_the_whole_list(
    query, role, expected
):
    state = SearchState(topic="gulls and terns")
    mentions = read_mentions(query, CLOCK)
    applied = apply_roles(state, mentions, {"1": role}, "terns", "refine")
    assert applied.state.topic == "terns"
    notices = turn_notices(query, state, mentions, applied)
    assert omitted_labels(notices) == expected


def test_a_refusal_before_a_location_keeps_the_location():
    applied = run(
        "rainfall without PDF in Taipei",
        ["exclude", "include"],
        "rainfall",
        "new_search",
    )
    assert applied.state.place == "prefer:63000"
    assert not applied.notices
    for query in (
        "not PDF in Taipei",
        "not about Taipei",
        "without rain Taipei",
    ):
        assert read_mentions(query)[-1].cue != "exclude"
    for query in ("not Taipei", "without Taipei"):
        assert read_mentions(query)[0].cue == "exclude"
    state = {"topic": "accidents", "place": "county:63000"}
    applied = run(
        "accidents without injuries in Taipei",
        ["include"],
        "accidents",
        state=state,
    )
    assert applied.state.place == "county:63000"
    assert not applied.notices


@pytest.mark.parametrize("words", ["not near", "not around"])
@pytest.mark.parametrize(
    ("places", "names"),
    [
        ("Taipei", ["Taipei"]),
        ("25.05, 121.5.", ["25.05, 121.5"]),
        ("Taipei or Kaohsiung", ["Taipei", "Kaohsiung"]),
        ("Taipei, Hualien or Yilan", ["Taipei", "Hualien", "Yilan"]),
    ],
)
def test_a_refused_neighbourhood_cannot_become_a_filter(words, places, names):
    query = f"rainfall {words} {places}"
    found = read_mentions(query)
    assert [item.text for item in found] == names
    for item in found:
        assert allowed_roles(item, SearchState()) == ("unsure", "exclude")
    applied = run(query, ["exclude"] * len(names), "rainfall", "new_search")
    assert applied.state.place is None
    (notice,) = applied.notices
    assert all(name in notice for name in names)


@pytest.mark.parametrize("place", ["Taipei", "25.05, 121.5"])
def test_a_refused_neighbourhood_leaves_a_copied_question(place):
    query = f"Rain not near {place}"
    applied = run(query, ["exclude"], query, "new_search")
    assert applied.state.topic == "Rain"


@pytest.mark.parametrize(
    ("rest", "roles", "area"),
    [
        (
            "Taipei, within 5 km of 24.15, 120.67",
            ["include"],
            "radius:120.6700000,24.1500000,5.000000",
        ),
        ("Sun Moon Lake in Nantou County or Taipei", ["near"] * 2, None),
        ("Sun Moon Lake in Nantou County", ["include"], "prefer:10008"),
        (
            "Taipei or around Sun Moon Lake in Nantou County",
            ["near"] * 2,
            None,
        ),
        ("Taipei or near Kaohsiung", ["exclude", "near"], "near:64000"),
        ("Taipei, only near 25.05, 121.5", ["near"] * 2, "near:63000"),
    ],
)
def test_not_near_applies_only_to_a_list_of_every_place(rest, roles, area):
    query = f"rainfall not near {rest}"
    assert "exclude" not in {item.cue for item in read_mentions(query)}
    applied = run(query, roles, "rainfall", "new_search")
    assert applied.state.place == area


@pytest.mark.parametrize("role", ["include", "near", "unsure"])
def test_a_copied_refusal_without_a_subject_keeps_the_other_filter(role):
    query = "not near Sun Moon Lake in Nantou County, CSV only"
    applied = run(query, [role, "only"], query, "new_search")
    assert applied.state.formats.include == ["CSV"]


@pytest.mark.parametrize(
    "query", ["25.05, 121.5.", "near 25.05, 121.5.", "near Taipei in 2020?"]
)
def test_punctuation_alone_is_no_topic(query):
    unsure = ["unsure"] * len(read_mentions(query))
    applied = run(query, unsure, query, "new_search")
    assert not applied.state.topic


def test_a_replacement_can_still_show_the_refused_place():
    applied = run(
        "不要台北，改成台南",
        ["exclude", "include"],
        state={"topic": "潮位", "place": "county:63000"},
    )
    assert applied.state.place == "prefer:67000"
    assert applied.placed == {"1": "ended", "2": "state"}
    assert "仍可能包含「台北」" in applied.notices[0]
    applied = run("不要宜蘭，改看花蓮", ["exclude", "include"], state=IBIS)
    assert applied.state.place == f"prefer:{HUALIEN}"
    assert "仍可能包含「宜蘭」" in applied.notices[0]


@pytest.mark.parametrize(
    ("query", "field", "value"),
    [
        ("no CC BY", "licence", "cc-by"),
        ("不要 CC BY", "licence", "cc-by"),
        ("no English", "language", "eng"),
        ("不要英文資料", "language", "eng"),
        ("no CSV", "formats", "CSV"),
        ("不用 PDF 了", "formats", "PDF"),
        ("不用 PDF 檔了", "formats", "PDF"),
        ("不用 PDF 了吧", "formats", "PDF"),
    ],
)
def test_refusal_cannot_lift_an_exclusion(query, field, value):
    state = SearchState.model_validate(
        {"topic": "birds", field: {"exclude": [value]}}
    )
    (mention,) = read_mentions(query, CLOCK)
    applied = run(query, ["remove"], state=state.model_dump())
    assert applied.state == state
    assert "remove" not in allowed_roles(mention, state)
    assert applied.notices


@pytest.mark.parametrize(
    "query",
    [
        "not filetype:pdf",
        "except filetype:pdf",
        "excluding format: PDF",
        "不要 格式:PDF",
        "-filetype:pdf",
        "格式:-PDF",
        "格式: -PDF",
    ],
)
def test_label_keeps_a_refusal(query):
    state = SearchState(topic="birds")
    (mention,) = read_mentions(query)
    assert allowed_roles(mention, state) == ("unsure", "exclude")
    applied = run(query, ["exclude"], state=state.model_dump())
    assert applied.state.formats
    assert applied.state.formats.exclude == ["PDF"]
    assert not applied.notices


@pytest.mark.parametrize(
    "query",
    [
        "雨量 不要 before:2014",
        "不要 before:2014 的鳥類",
        "birds excluding before:2014",
        "birds not before: 2014",
        "birds except after:2014",
    ],
)
def test_a_bound_cannot_reverse_a_refusal(query):
    (mention,) = read_mentions(query)
    assert allowed_roles(mention, SearchState()) == ("unsure", "exclude")
    applied = run(query, ["exclude"], "birds", "new_search")
    assert applied.state.time is None
    assert applied.placed == {"1": "notice"}
    assert "2014" in "".join(applied.notices)


@pytest.mark.parametrize(
    "query", ["rain not -PDF", "不要 -PDF", "not -filetype:pdf"]
)
def test_double_negative_sign_is_omitted(query):
    (mention,) = read_mentions(query)
    assert allowed_roles(mention, SearchState()) == ("unsure",)
    applied = run(query, ["unsure"], "rain", "new_search")
    assert applied.state.formats is None
    assert "pdf" in "".join(applied.notices).lower()


def test_a_refused_place_cannot_be_preferred():
    query = "水質 -台北"
    (mention,) = read_mentions(query)
    assert allowed_roles(mention, SearchState()) == ("unsure", "exclude")
    applied = run(query, ["exclude"], "水質", "new_search")
    assert applied.state == SearchState(topic="水質")
    assert "台北" in "".join(applied.notices)


def test_publisher_refusal_cannot_lift_an_exclusion():
    state = SearchState(topic="birds", publisher={"exclude": ["北岸台"]})
    mention = Mention("publisher", "北岸台", ("北岸台",), "undecided")
    applied = apply_roles(state, (mention,), {"1": "remove"}, None, "refine")
    assert applied.state == state
    assert "remove" not in allowed_roles(mention, state)
    assert applied.notices


def test_place_refusal_cannot_silently_lift_a_limit():
    state = SearchState(topic="birds", place=f"county:{YILAN}")
    applied = run("不要宜蘭", ["remove"], state=state.model_dump())
    assert applied.state == state
    assert applied.notices


@pytest.mark.parametrize(
    ("query", "extra"),
    [
        ("2012, winter, CSV", "winter"),
        ("2012, waterbirdsong, CSV", "waterbirdsong"),
        ("2012, WaterBirdSong, CSV", "WaterBirdSong"),
    ],
)
def test_only_the_unapplied_condition_is_named(query, extra):
    state = SearchState(topic="waterbirds")
    applied = run(query, ["include", "unsure"], state=state.model_dump())
    notices = turn_notices(query, state, read_mentions(query, CLOCK), applied)
    assert "CSV" in "".join(notices)
    assert extra not in "".join(notices)


@pytest.mark.parametrize(
    ("query", "label"),
    [
        ("tides not published by Bay Lab", "Bay Lab"),
        ("潮位，不要臺南市政府發布的", "臺南市政府"),
    ],
)
def test_a_publisher_refusal_cannot_become_an_inclusion(query, label):
    found = read_mentions(query, publisher_labels=[label])
    state = SearchState()
    (item,) = found
    assert "include" not in allowed_roles(item, state)
    result = apply_roles(state, found, {"1": "exclude"}, "潮位", "new_search")
    assert result.state.publisher.exclude == [label]
    assert result.state.publisher.include == []
    assert result.placed == {"1": "state"}


def test_excluded_places_share_a_notice_that_explains_the_limit():
    roles = ["exclude", "exclude", "include"]
    applied = run("不要花蓮，不要宜蘭，SPSS 檔", roles, state=IBIS)
    ended = {**IBIS, "place": None}
    assert applied.state == SearchState.model_validate(ended)
    omitted, excluded, removed = applied.notices
    assert omitted == "未套用的條件：SPSS。"
    assert excluded == "目前無法排除地區，結果可能包含花蓮。"
    assert excluded.items[0]["code"] == "place_exclusion_unapplied"
    assert "宜蘭" in removed
    assert "花蓮" not in removed


@pytest.mark.parametrize(
    ("query", "phrase"),
    [
        ("不要 2020 年以前的", "排除 2020 年以前"),
        ("2020 年以後的不要", "排除 2020 年以後"),
        ("exclude data before 2020", "排除 before 2020"),
        ("skip 2020 and later", "排除 2020 and later"),
        ("不要 2020 年的", "排除 2020 年。"),
    ],
)
def test_a_notice_names_the_whole_excluded_period(query, phrase):
    mentions = read_mentions(query, CLOCK, None)
    state = SearchState(topic="dune")
    result = apply_roles(state, mentions, {"1": "exclude"}, None, "refine")
    assert result.state == state
    assert phrase in "".join(result.notices)


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("排除宜蘭", "place"),
        ("not Yilan", "place"),
        ("不要 2004 到 2009 年", "time"),
        ("exclude 2004-2009", "time"),
    ],
)
def test_an_excluded_limit_ends_and_the_person_is_told(query, field):
    applied = run(query, ["exclude"], state=IBIS)
    assert getattr(applied.state, field) is None
    assert applied.placed == {"1": "ended"}
    assert applied.notices


@pytest.mark.parametrize(
    "period", [{"start": "2020", "end": None}, {"start": None, "end": "2023"}]
)
@pytest.mark.parametrize("verb", ["remove", "exclude"])
def test_a_period_with_two_ends_does_not_end_an_open_one(period, verb):
    state = SearchState(topic="water", time=period)
    query = f"{verb} 2020 to 2023"
    applied = run(query, [verb], state=state.model_dump())
    assert applied.state == state
    assert applied.placed == {"1": "notice"}
    assert "2020 to 2023" in applied.notices[0]


@pytest.mark.parametrize(
    "query", ["取消2020年至今", "取消2020年到現在", "Remove 2020 to now"]
)
def test_a_period_until_today_names_the_period_from_its_start(query):
    since = {"start": "2020", "end": None}
    state = SearchState(topic="water", time=since)
    applied = run(query, ["remove"], state=state.model_dump())
    assert applied.state.time is None
    assert not applied.notices
    until = SearchState(topic="water", time={"start": None, "end": "2020"})
    assert run(query, ["remove"], state=until.model_dump()).state == until


@pytest.mark.parametrize(
    "period", [{"start": "2020", "end": None}, {"start": None, "end": "2020"}]
)
def test_a_year_names_the_open_period_that_it_bounds(period):
    state = SearchState(topic="water", time=period)
    applied = run("取消2020年", ["remove"], state=state.model_dump())
    assert applied.state.time is None
    assert not applied.notices
