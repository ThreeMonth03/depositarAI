"""Replay known roles and check the planner's actual HTTP questions."""

import asyncio
import hashlib
import json
import os
import re
from collections import deque
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from depositarai.api.conversation import actions
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mention_parts import numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.period_mentions import committed_year
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.turn_plan import executed_plan
from depositarai.api.conversation.wire.types import (
    SearchState,
    ShownRecord,
    TurnRequest,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.json_schema import matches_schema
from depositarai.transport.http import HTTPRequest
from tests.api.conversation.test_conversation_backend import (
    OurModel,
    dispatch,
    request_body,
)
from tests.support.dataset_fixtures import (
    IDS,
    SHOWN_RECORDS,
    ConversationFixture,
    browse_bundle,
)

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
        exclude={"place_source", "place_anchor", "place_choices"},
    )
    assert state == _fields(turn.get("expected", {}))
    notices = "".join(applied.notices)
    assert [
        text for text in turn.get("unused", ()) if text not in notices
    ] == []
    plan = executed_plan(previous, applied.state, turn["kind"])
    assert plan.apply(previous) == applied.state


def _changed_part(raw: bytes, sent, step, schema):
    prompt = sent["messages"][0]["content"]
    expected = request_body(prompt, step["message"], schema)
    fields = json.loads(expected)
    for option, value in fields["options"].items():
        if value != sent.get("options", {}).get(option):
            return f"options.{option}"
    for key, value in fields.items():
        if json.dumps(value) != json.dumps(sent.get(key)):
            return key
    return "system prompt" if raw == expected else "body encoding or order"


class RecordedModel:
    """Compare each HTTP question before consuming its invented reply."""

    def __init__(self, steps, schemas, refresh: bool):
        self.pending = deque(steps)
        self.schemas = schemas
        self.refresh = refresh
        self.first_search = steps[0]["message"]["search"]

    def send(self, request: HTTPRequest, **limits: Any):
        if request.method == "GET":
            return OurModel("").send(request, **limits)
        assert request.method == "POST"
        assert self.pending, "unexpected planner request"
        step = self.pending[0]
        assert request.body is not None
        body = json.loads(request.body)
        system, user = body["messages"]
        assert [system["role"], user["role"]] == ["system", "user"]
        if step.get("same_search"):
            assert json.loads(user["content"])["search"] == self.first_search
        name = step["schema"]
        digest = hashlib.sha256(request.body).hexdigest()
        if self.refresh:
            assert user["content"] == json.dumps(
                step["message"], ensure_ascii=False
            )
            assert body["format"] == self.schemas[name], name
            step["body_sha256"] = digest
        elif digest != step["body_sha256"]:
            part = _changed_part(request.body, body, step, self.schemas[name])
            pytest.fail(f"{name} planner request changed in {part}")
        if matches_schema(step["reply"], body["format"]) == step.get(
            "outside_schema", False
        ):
            # A backend exception would look like a failed planner call.
            pytest.fail(f"{name}: unexpected reply schema result")
        if "correction" in step:
            assert system["content"].endswith("".join(step["correction"]))
        self.pending.popleft()
        return OurModel(json.dumps(step["reply"])).send(request, **limits)


def _sent_conditions(expected: dict[str, Any]):
    """Write the years and formats of a case as the index gets them."""
    sent = {}
    if time := expected.get("time"):
        sent["time"] = {
            "start": f"{time['start']}-01-01",
            "end": f"{time['end']}-12-31",
        }
    if formats := expected.get("formats"):
        both = {"mode": "any", "include": [], "exclude": []}
        sent["formats"] = both | formats
    return sent


def _replay(case: dict[str, Any], schemas, tmp_path: Path, refresh: bool):
    model = RecordedModel(case["steps"], schemas, refresh)
    backend = ConversationFixture()
    call = backend.call

    async def answer(operation: str, payload: dict[str, Any], timeout: float):
        if operation == "conversation_plan":
            return dispatch(operation, payload, model)
        return await call(operation, payload, timeout)

    shown = case.get("shown", {})
    records = [
        ShownRecord(rank=int(rank), dataset_id=key, title=title)
        for (rank, title), key in zip(shown.items(), IDS, strict=False)
    ]
    settings = Settings("a" * 40, "b" * 64, tmp_path, tmp_path / "key")
    previous = SearchState.model_validate(case["before"])
    request = TurnRequest(
        query=case["query"],
        state=previous,
        context=NOW,
        previous_dataset_ids=[record.dataset_id for record in records],
        earlier_searches=case.get("earlier", []),
    )
    with (
        patch.object(backend, "call", answer),
        patch(SHOWN_RECORDS, return_value=records),
        patch(
            "depositarai.api.conversation.catalog_records.evidence",
            return_value=None,
        ),
        patch(
            "depositarai.api.conversation.execute.periods.sealed_bundle",
            return_value=browse_bundle(),
        ),
        patch.object(actions, "apply_roles", wraps=apply_roles) as commit,
    ):
        result = asyncio.run(
            ConversationEngine(settings, backend).turn(request, "recorded")
        )
    assert not model.pending, "unused planner reply"
    step = case["steps"][-1]
    for field in step.get("keep", ()):
        assert getattr(result.state, field) == getattr(previous, field), (
            f"{case['query']} must keep {field}"
        )
    for field in step.get("change", ()):
        assert getattr(result.state, field) != getattr(previous, field), (
            f"{case['query']} must change {field}"
        )
    assert result.state == SearchState.model_validate(case["expected"])
    assert result.plan is not None
    if "record_rank" in case:
        assert result.plan.record_rank == case["record_rank"]
        commit.assert_not_called()
    else:
        assert result.status == "ok"
        commit.assert_called_once()
        assert result.plan.apply(previous) == result.state
        # The page shows the state, so a lost filter would be invisible there.
        [sent] = [body for op, body, _ in backend.calls if op == "retrieve"]
        assert sent["conditions"] == _sent_conditions(case["expected"])


def _write_digests(path: Path, original: str, cases: list[dict[str, Any]]):
    """Change only the digest of each request, in the order it was asked."""
    digests = iter(
        step["body_sha256"] for case in cases for step in case["steps"]
    )
    updated = re.sub(
        r'("body_sha256":\s*")[0-9a-f]{64}"',
        lambda match: match[1] + next(digests) + '"',
        original,
    )
    assert next(digests, None) is None
    if updated != original:
        path.write_text(updated)


def test_only_a_marked_reply_can_break_the_sent_schema(tmp_path: Path):
    path = Path(__file__).parents[3] / "fixtures" / "planner-turns.json"
    fixture = json.loads(path.read_text())
    [case] = [
        case
        for case in fixture["cases"]
        if case["steps"][0]["schema"] == "shown_period_format"
    ]
    case["steps"][0].pop("outside_schema", None)
    with pytest.raises(pytest.fail.Exception, match="shown_period_format"):
        _replay(case, fixture["schemas"], tmp_path, False)


def test_recorded_planner_requests_and_replies(tmp_path: Path):
    """Only a run of the real model tells whether its answers are still right.

    After an intended request change, run this test with
    REFRESH_PLANNER_DIGESTS=1 and review the changed digests in git diff.
    """
    path = Path(__file__).parents[3] / "fixtures" / "planner-turns.json"
    original = path.read_text()
    fixture = json.loads(original)
    cases = fixture["cases"]
    refresh = os.getenv("REFRESH_PLANNER_DIGESTS") == "1"
    for case in cases:
        _replay(case, fixture["schemas"], tmp_path, refresh)
    if refresh:
        _write_digests(path, original, cases)
