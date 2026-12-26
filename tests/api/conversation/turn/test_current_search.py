"""The page and the planner use the same examples of a copied question."""

import json
from pathlib import Path
from typing import Any

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import numbered, read_mentions
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.types import SearchState
from depositarai.query_text import checked_query

EXAMPLES = Path(__file__).parents[4] / "web/tests/current-search.json"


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
