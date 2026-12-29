"""Check failure reports, cancellation and the privacy of diagnostics."""

import asyncio
import json
from dataclasses import replace
from typing import ClassVar

import pytest
import yaml

from depositarai.api.conversation.agents import load
from depositarai.api.conversation.agents.load import DEFAULT
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import MessagePiece, Piece, prepare
from depositarai.api.conversation.message import MessageReading
from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import UNAVAILABLE
from depositarai.api.conversation.wire.types import TurnRequest
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.support.dataset_fixtures import (
    CONDITIONS,
    ConversationFixture,
    report,
)
from tests.support.site_flow import site_engine

from .fixtures import rows


@pytest.mark.parametrize(
    ("failure", "stage"),
    [
        ("map", "condition_filter_unavailable"),
        ("browse", "browse_unavailable"),
        ("withdrawals", "eligibility_unavailable"),
        ("retrieve", "retrieval_unavailable"),
        ("condition_states", "condition_filter_unavailable"),
    ],
)
def test_search_logs_one_failure(
    caplog, tmp_path, failure, stage, monkeypatch
):
    backend = ConversationFixture()
    settings = SETTINGS
    if failure == "withdrawals":
        settings = replace(settings, eligibility_root=tmp_path)
    else:
        backend.fail = failure
    if failure == "condition_states":
        backend.retrieval = {
            **report("氣候", conditions=CONDITIONS),
            "vector_fallback": True,
        }
    engine = ConversationEngine(settings, backend)
    request = ConditionEditRequest.model_validate(
        {
            "edit": {
                "op": "restore",
                "state": {"topic": "氣候", **CONDITIONS},
            },
            "state": {"topic": "水質"},
        }
    )
    if failure in {"map", "browse"}:
        from depositarai.api.conversation.execute import search

        async def missing(*_):
            return None

        monkeypatch.setattr(search.asyncio, "to_thread", missing)
        state = (
            {"browse": True}
            if failure == "browse"
            else {
                "topic": "水質",
                "place": "county:63000",
                "place_source": "map",
            }
        )
        request = ConditionEditRequest.model_validate(
            {
                "edit": {"op": "restore", "state": state},
                "state": {"topic": "氣候"},
            }
        )
    reply = asyncio.run(engine.turn(request, "test"))
    assert (reply.status, reply.message) == ("unavailable", UNAVAILABLE)
    assert reply.search is None
    assert reply.state == request.state
    assert stage not in reply.model_dump_json()
    assert [
        json.loads(line)
        for line in caplog.messages
        if "conversation_failed" in line
    ] == [
        {"event": "conversation_failed", "request_id": "test", "stage": stage}
    ]


@pytest.mark.parametrize(
    ("returned", "expected"),
    [
        (("private words", None), "expected one of"),
        (("read", "private words"), "read requires MessageReading"),
        (None, "return (outcome, value)"),
    ],
)
def test_failed_step_logs_only_the_contract(caplog, returned, expected):
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    step = engine.extensions.steps["read"]

    class Broken(Piece):
        Input = TurnRequest
        Output: ClassVar = {"read": MessageReading}

        async def run(self, turn, value):
            return returned

    engine.extensions.steps["read"] = step._replace(piece=Broken())
    reply = asyncio.run(
        engine.turn(TurnRequest(query="private words"), "test")
    )
    assert reply.status == "unavailable"
    assert "conversation_failed" in caplog.text
    assert json.loads(caplog.messages[-1])["step"] == "read"
    assert expected in caplog.text
    assert "private words" not in caplog.text


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_piece_exception_respects_cancellation(error, caplog):
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    step = engine.extensions.steps["read"]

    class Broken(Piece):
        Input = TurnRequest
        Output: ClassVar = {"read": MessageReading}

        async def run(self, turn, value):
            raise error("private words")

    engine.extensions.steps["read"] = step._replace(piece=Broken())
    task = engine.turn(TurnRequest(query="氣候"), "test")
    if error is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(task)
    else:
        assert asyncio.run(task).status == "unavailable"
        assert json.loads(caplog.messages[-1])["step"] == "read"
        assert json.loads(caplog.messages[-1])["kind"] == "RuntimeError"
        assert "private words" not in caplog.text
    assert engine.slots.used == 0


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("summary: [{id: x}]\nsummary: []", "line 2: summary stands twice"),
        (
            "summary:\n- id: EXAMPLE_PRIVATE_TEXT\n  class: !!int xyz",
            "summary: row 1: line 3: class",
        ),
        (
            "message: [{}, {id: EXAMPLE_PRIVATE_TEXT, class: missing.Bad}]",
            "message: row 2: id",
        ),
        (
            "message: [{}, {id: x, class: EXAMPLE_PRIVATE_TEXT.Bad}]",
            "message: row 2: class",
        ),
        (
            "summary: [{id: x, class: "
            "depositarai.api.conversation.overview.ask.CollectRecords, "
            "next: {records: EXAMPLE_PRIVATE_TEXT}}]",
            "row 1: next.records",
        ),
        (
            "summary: [{id: x, class: "
            "depositarai.api.conversation.overview.ask.CollectRecords, "
            "next: {records: EXAMPLE_PRIVATE_TEXT, extra: end}}]",
            "row 1: next",
        ),
    ],
)
def test_flow_location_without_values(tmp_path, source, expected):
    (tmp_path / "flow.yaml").write_text(source)
    with pytest.raises(SettingsError) as caught:
        load.load(load.read_settings(None), tmp_path)
    assert expected in str(caught.value)
    assert "EXAMPLE_PRIVATE_TEXT" not in str(caught.value)


def test_installed_flow_is_read_once(monkeypatch):
    calls = []
    read = load.read_yaml

    def record(*args):
        calls.append(args[0])
        return read(*args)

    monkeypatch.setattr(load, "read_yaml", record)
    load._load_flow(None)
    assert calls == [DEFAULT]


def test_bad_connections_keep_file_text_out_of_service_errors(tmp_path):
    plan = rows()
    plan[1]["id"] = "private_source"
    plan[0]["entry"]["message"] = "private_source"
    plan[1]["next"]["read"] = "private_target"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    with pytest.raises(SettingsError) as caught:
        site_engine(tmp_path)
    assert "private_" not in str(caught.value)
    assert "row 2: next.read" in str(caught.value)
    assert "MessageReading" in str(caught.value)
    assert "row 3" in str(caught.value)


@pytest.mark.parametrize(
    "change",
    [
        {"id": "private_source"},
        {"private_key": 1},
        {"next": {"private_outcome": "end"}},
    ],
)
def test_wrong_names_stay_out_of_service_errors(change):
    plan = rows()
    plan[1]["id"] = "private_source"
    plan[2].update(change)
    with pytest.raises(SettingsError) as caught:
        prepare(plan, MessagePiece)
    assert "private_" not in str(caught.value)
