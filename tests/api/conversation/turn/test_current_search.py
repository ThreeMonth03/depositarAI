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
