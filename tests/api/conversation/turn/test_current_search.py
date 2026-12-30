"""The page and the planner use the same examples of a copied question."""

import json
from pathlib import Path
from typing import Any

import pytest

from depositarai.api.conversation.places.names import foreign_areas
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mention_parts import numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.types import SearchState
from depositarai.query_text import checked_query

WEB = Path(__file__).parents[4] / "web"
EXAMPLES = WEB / "tests/current-search.json"
AREAS = WEB / "src/generated/map-areas.json"


@pytest.mark.parametrize("example", json.loads(EXAMPLES.read_text("utf-8")))
@pytest.mark.parametrize("locale", ["en", "zh-TW"])
def test_current_question(example: dict[str, Any], locale: str):
    state = SearchState()
    expected = SearchState.model_validate(example["state"])
    mentions = read_mentions(checked_query(example[locale]))
    roles = {}
    for number, mention in numbered(mentions).items():
        assert mention.cue in {
            "",
            "only",
            "nearby",
            "from",
            "until",
            "together",
            "exclude",
        }
        role = {"nearby": "near", "exclude": "exclude"}.get(
            mention.cue, "include"
        )
        assert role in allowed_roles(mention, state)
        roles[number] = role
    applied = apply_roles(state, mentions, roles, expected.topic, "new_search")
    assert not applied.needs_topic
    for field in ("topic", "time", "place", "formats", "extensions"):
        assert getattr(applied.state, field) == getattr(expected, field)


@pytest.mark.parametrize("words", ["rain, only in {}", "雨量，只限{}"])
def test_the_name_of_every_district_is_read(words: str):
    areas = json.loads(AREAS.read_text("utf-8"))["areas"]
    districts = {
        areas[code[:5]]["name"] + area["name"]: (f"county:{code}",)
        for code, area in areas.items()
        if len(code) == 8
    }
    assert len(districts) == 368
    assert {
        name: mention.values
        for name in districts
        for mention in numbered(read_mentions(words.format(name))).values()
    } == districts


@pytest.mark.parametrize(
    ("text", "place"),
    [("香港鄉村的雨量", "香港"), ("日本鄉村", "日本"), ("琉球的雨量", "琉球")],
)
def test_the_countryside_of_a_foreign_place_stays_abroad(
    text: str, place: str
):
    [mention] = numbered(read_mentions(text)).values()
    assert (mention.text, mention.values) == (place, ())


def test_the_township_is_not_a_foreign_place_in_either_script():
    assert foreign_areas("屏東縣琉球乡") == ()
    assert foreign_areas("屏東縣琉球鄉") == ()
    assert foreign_areas("琉球村的雨量") == ("琉球",)


@pytest.mark.parametrize(
    ("text", "county"),
    [
        ("屏東小琉球的雨量", "10013"),
        ("臺中國小學區", "66000"),
        ("台南非都市土地", "67000"),
        ("屏東加油站", "10013"),
        ("高雄大寮國中", "64000"),
        ("臺南沿海地區的水質", "67000"),
        ("雲林國中國小的學生", "10009"),
        ("臺中國中國小的學生", "66000"),
    ],
)
def test_two_words_can_spell_a_foreign_name(text, county):
    [mention] = read_mentions(text)
    assert mention.values == (f"county:{county}",)


def test_a_foreign_name_beside_other_words_stays_abroad():
    assert foreign_areas("小琉球和琉球的雨量") == ("琉球",)
    assert foreign_areas("臺灣和美國的海嘯") == ("美國",)
    assert foreign_areas("美國中國貿易") == ("美國", "中國")
    assert foreign_areas("台中寮國移工") == ("寮國",)
    assert foreign_areas("台北韓國航班") == ("韓國",)
    assert foreign_areas("台南非洲移民") == ("非洲",)
    assert foreign_areas("東南澳洲的地震") == ("澳洲",)
    assert foreign_areas("屏東有關西班牙的史料") == ("西班牙",)
    assert foreign_areas("海地的雨量") == ("海地",)


@pytest.mark.parametrize(
    ("text", "place"),
    [
        ("台北韓國航班", None),
        ("台南非洲移民", None),
        ("屏東加油站", "prefer:10013"),
    ],
)
def test_the_filter_follows_the_place_that_is_named(text, place):
    state = SearchState(topic="航班", place="county:63000")
    mentions = read_mentions(text)
    roles = dict.fromkeys(numbered(mentions), "include")
    applied = apply_roles(state, mentions, roles, "航班", "refine")
    assert applied.state.place == place
