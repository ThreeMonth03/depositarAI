"""Check the steps and tool calls taken by an operator's flow."""

import asyncio
import shutil
import socket
import sys
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest

from depositarai.api.conversation import catalog_records
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import MessagePiece, prepare
from depositarai.api.conversation.planning import PlannerDecision
from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    browse_bundle,
    in_memory,
    report,
)
from tests.support.site_flow import route, search, site_engine

from .fixtures import rows


class CustomCount(MessagePiece[PlannerDecision]):
    Input = PlannerDecision
    Output: ClassVar[dict[str, type]] = {"search_words": TurnResponse}

    async def run(self, turn, value):
        return "search_words", turn.response(
            "ok", "Custom", reason="catalog_count"
        )


def test_a_sites_own_count_keeps_its_answer(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    plan = rows()
    row = next(row for row in plan if row.get("id") == "count")
    row.update(
        {"class": f"{__name__}.CustomCount", "next": {"search_words": "end"}}
    )
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.extensions = replace(
        engine.extensions, steps=prepare(plan, MessagePiece)
    )
    backend.plan = {"kind": "count", "topic": "people"}
    request = TurnRequest(query="How many people in 2020?")
    result = asyncio.run(engine.turn(request, "test"))
    assert result.message == "Custom"
    assert [op for op, *_ in backend.calls].count("conversation_plan") == 1


def test_site_route_checks_order_forbidden_steps_and_exact_calls(
    previous_site,
):
    site = previous_site
    site.backend.agent_choice = {"agent": "units"}
    args = {"length": 3, "unit": "foot"}
    use = {"tool": "convert", "input": args}
    batch = {"uses": [use, use]}
    done = {"answer": "0.914 metres"}
    query = "3 feet in metres?"
    result = route(site, query, batch, done)
    read, judge = ("read", "read"), ("judge", "agents")
    result.check(
        read,
        ("agents", "answered"),
        forbidden=["plan"],
        calls=[("convert", args)],
    )
    assert result.reply.answer.agent == "units"
    assert result.steps[0] == ("tidy", "ready")
    for required in [(judge, read), (read, read), (("read", "other"),)]:
        with pytest.raises(AssertionError):
            result.check(*required, calls=result.calls)
    with pytest.raises(AssertionError):
        result.check(forbidden=["judge"], calls=result.calls)
    for calls in ([], result.calls * 2, [("convert", {})]):
        with pytest.raises(AssertionError):
            result.check(calls=calls)
    with pytest.raises(AssertionError, match="missing"):
        route(site, query, batch)
    with pytest.raises(AssertionError, match="unused"):
        route(site, query, batch, done, done)
    site.backend.scope = {"decision": "unsafe"}
    refused = route(site, query)
    refused.check(("judge", "refused"), forbidden=["agents", "plan"])
    assert refused.reply.reason == "unsafe"


def test_route_distinguishes_numbers_from_booleans(previous_site):
    site = previous_site
    site.backend.agent_choice = {"agent": "units"}
    args = {"length": 1, "unit": "foot"}
    use = {"tool": "convert", "input": args}
    result = route(site, "One foot?", {"uses": [use]}, {"answer": "0.305 m"})
    result.check(calls=[("convert", {"unit": "foot", "length": 1})])
    wrong = [("convert", {**args, "length": True})]
    with pytest.raises(AssertionError) as error:
        result.check(calls=wrong)
    assert str(wrong) in str(error.value)
    assert str(result.calls) in str(error.value)


def test_route_forbids_a_step_that_raised(tmp_path, monkeypatch):
    async def broken(turn, value):
        raise ValueError

    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    site = site_engine(tmp_path)
    monkeypatch.setattr(site.extensions.steps["plan"].piece, "run", broken)
    result = route(site, "氣候")
    assert result.reply.status == "unavailable"
    with pytest.raises(AssertionError, match="forbidden step plan"):
        result.check(forbidden=["plan"])
    with pytest.raises(AssertionError, match="expected"):
        result.check(("plan", "planned"))


def test_previous_site_keeps_counting_after_its_rewrite(
    previous_site, monkeypatch
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = previous_site
    engine.backend.plan = {"kind": "count"}
    request = TurnRequest(query="How many  datasets?")
    result = asyncio.run(engine.turn(request, "test"))
    assert result.reason == "catalog_count"
    assert result.count_selection is not None
    assert result.search is None
    assert result.plan is None
    calls = {op: payload for op, payload, *_ in engine.backend.calls}
    assert "conversation_choose_agent" in calls
    assert calls["scope"]["literal_query"] == "How many datasets?"
    engine.backend.calls.clear()
    engine.search.facets.bundle = browse_bundle()
    query = "How many herons did the survey find in Tainan in 2020?"
    result = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
    assert result.status == "clarification_required"
    assert result.reason == "catalog_count"
    assert [op for op, *_ in engine.backend.calls].count(
        "conversation_plan"
    ) == 1


def test_without_count_the_original_planner_browses_by_format(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    plan = [row for row in rows() if row.get("id") != "count"]
    del next(row for row in plan if row.get("id") == "plan")["next"]["count"]
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.extensions = replace(
        engine.extensions, steps=prepare(plan, MessagePiece)
    )
    monkeypatch.setattr(
        "depositarai.api.conversation.execute.periods.sealed_bundle",
        lambda _: browse_bundle(),
    )
    backend.plan = {"kind": "new_search", "roles": {"CSV": "include"}}
    request = TurnRequest(query="How many datasets have a CSV file?")
    reply = asyncio.run(engine.turn(request, "test"))
    assert reply.state.browse and reply.search
    payload = backend.calls[1][1]
    assert "count" not in str(payload["reply_schema"])
    assert not payload.get("counts")


def test_site_engine_checks_settings_and_runs_literal_flow(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    file = tmp_path / "extensions.yaml"
    file.write_text("agents: []")
    with pytest.raises(SettingsError, match="agents"):
        site_engine(tmp_path)
    file.write_text("{}")
    file = tmp_path / "extensions.json"
    file.write_text('{"agents": []}')
    with pytest.raises(SettingsError, match="agents"):
        site_engine(tmp_path)
    engine = site_engine(tmp_path, literal=True)
    assert engine.settings.literal_search
    assert not engine.extensions.summary
    assert "topic" in engine.extensions.steps


def test_search_reports_a_blocked_wakeup_before_waiting(tmp_path, monkeypatch):
    def denied(*args):
        raise PermissionError

    site = site_engine(tmp_path)
    monkeypatch.setattr(socket.socket, "send", denied)
    monkeypatch.setattr(site, "turn", pytest.fail)
    with pytest.raises(RuntimeError, match="socket pair"):
        search(site, "water")


def test_first_question_does_not_read_titles(monkeypatch):
    def fail(_):
        pytest.fail("There are no previous titles to read")

    monkeypatch.setattr(catalog_records, "sealed_bundle", fail)
    assert not catalog_records.shown_records(
        SETTINGS, TurnRequest(query="水質")
    )


def test_site_engine_supplies_previous_titles(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    engine = site_engine(tmp_path, monkeypatch=monkeypatch)
    engine.backend.plan = {"kind": "new_search", "topic": "水質"}
    request = TurnRequest(
        query="水質",
        state=SearchState(topic="氣候"),
        previous_dataset_ids=IDS[:1],
    )
    asyncio.run(engine.turn(request, "test"))
    [payload] = [
        data
        for op, data, *_ in engine.backend.calls
        if op == "conversation_plan"
    ]
    assert report("氣候")["results"][0]["title"] in str(payload)


def test_site_folder_sets_up_a_localized_reply(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    (tmp_path / "flow.yaml").write_text(
        "message:\n- entry: {message: welcome, edit: welcome}\n"
        "- {id: welcome, class: welcome.Welcome, next: {sent: end}}\n"
    )
    shutil.copy(Path(__file__).parents[1] / "fixtures/welcome.py", tmp_path)
    try:
        engine = site_engine(tmp_path)
        for locale, expected in [("en", "A"), ("zh-TW", "B"), (None, "B")]:
            request = TurnRequest(query="氣候", locale=locale)
            reply = asyncio.run(engine.turn(request, "test"))
            assert reply.followup_notice == expected
        assert not engine.backend.calls
    finally:
        sys.modules.pop("welcome", None)
