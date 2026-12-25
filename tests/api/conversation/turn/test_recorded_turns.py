"""Replay messages with known roles through the readers and the state."""

import json
from pathlib import Path

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import (
    committed_year,
    numbered,
    read_mentions,
)
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.planner_models import executed_plan
from depositarai.api.conversation.wire.types import SearchState

TURNS = [
    json.loads(line)
    for line in (
        Path(__file__).parents[3] / "fixtures" / "condition-turns.jsonl"
    )
    .read_text()
    .splitlines()
]
NOW = {"reference_time": "2026-09-18T01:00:00Z", "timezone": "Asia/Taipei"}


def _fields(state):
    """Join the kind and the code of the area.

    The fixture keeps them apart, because together they look like a host and
    a port to the check of public text.
    """
    if area := state.get("place"):
        return {**state, "place": ":".join(*area.items())}
    return state


@pytest.mark.parametrize("turn", TURNS, ids=[turn["query"] for turn in TURNS])
def test_a_recorded_turn_commits_the_same_search(turn):
    previous = SearchState.model_validate(_fields(turn.get("state", {})))
    mentions = read_mentions(
        turn["query"],
        NOW if turn.get("relative") else None,
        committed_year(previous.time),
    )
    roles = turn.get("roles", {})
    offered = numbered(mentions)
    for key, role in roles.items():
        assert role in allowed_roles(offered[key], previous)
    applied = apply_roles(
        previous, mentions, roles, turn.get("topic"), turn["kind"]
    )
    # The anchor of a nearby area is no condition of its own.
    state = applied.state.model_dump(
        mode="json",
        exclude_defaults=True,
        exclude={"place_source", "place_anchor"},
    )
    assert state == _fields(turn.get("expected", {}))
    notices = "".join(applied.notices)
    assert [
        text for text in turn.get("unused", ()) if text not in notices
    ] == []
    plan = executed_plan(previous, applied.state, turn["kind"])
    assert plan.apply(previous) == applied.state
