"""Agents on the website: who is offered, who is asked, and what is shown."""

import json
import os
import shutil
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from depositarai.api.conversation.agents import load
from depositarai.api.conversation.agents.ask import STEP
from depositarai.api.conversation.agents.foreign_code import ForeignCode
from depositarai.api.conversation.agents.yaml_settings import read_yaml
from depositarai.api.conversation.wire.agent_settings import checked_settings
from depositarai.api.conversation.wire.turn_replies import (
    AgentAnswer,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import PreviousAnswer, SearchState
from depositarai.api.shared.model_slots import ModelSlots, current_model_slots
from depositarai.website_backend.app import create_app
from depositarai.website_backend.public_reply import browser_turn
from depositarai.website_backend.redis_sessions import _decode
from depositarai.website_backend.sessions import Session, encode_session
from depositarai.website_backend.settings import WebSettings
from tests.api.conversation.agents.test_answer import Echo, Site, use
from tests.api.conversation.test_conversation_backend import OurModel, dispatch
from tests.support.asgi_client import ASGITestClient
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream

TITLE = {"zh": "單位換算", "en": "Unit converter"}
AGENTS = {
    "units": {
        "title": TITLE,
        "when": "The message asks for another unit.",
        "prompt": "You convert.",
        "tools": [],
    }
}
HEADERS = {"X-Depositar-Access-Version": "3", "Origin": ORIGIN}


@pytest.mark.parametrize("outcome", ["invalid_json", "used"])
def test_a_printed_call_is_only_text(monkeypatch, tmp_path, outcome):
    async def inline(self, function, *args, seconds):
        return function(*args)

    def fail(*args):
        pytest.fail("the printed call ran")

    monkeypatch.setattr(ForeignCode, "run", inline)
    monkeypatch.setattr(Echo, "run", fail)
    call = "<tool_call>" + json.dumps(use("<b>hello</b>")) + "</tool_call>"
    content = json.dumps({"answer": call}) if outcome == "used" else call
    model = OurModel(content)

    class Trial(Site):
        async def call(self, operation, payload, timeout):
            if operation == STEP:
                return dispatch(operation, payload, model)
            return await super().call(operation, payload, timeout)

    slots = ModelSlots()
    token = current_model_slots.set(slots)
    try:
        reply = Trial().ask()
    finally:
        current_model_slots.reset(token)
    assert len(model.requests) == 1
    assert (
        f'depositar_model_replies_total{{stage="{STEP}",'
        f'outcome="{outcome}"}} 1\n'
    ) in slots.metrics()
    page = browser_turn(
        {
            "version": 1,
            "context_used": {
                "reference_date": "2026-10-28",
                "timezone": "Asia/Taipei",
            },
            "result": reply.model_dump(),
        },
        tmp_path / "unused",
    )["result"]
    if outcome == "used":
        assert page["message"] == {"text": call}
        assert page["answer"]["displays"] == []
    else:
        assert reply.answer is None
        assert call not in json.dumps(page)


def test_the_previous_site_still_corrects_the_model(tmp_path, monkeypatch):
    """From the first release on, never edit previous_site. If this fails,
    keep reading the old form and write the change into the release notes.
    """
    folder = Path(__file__).parents[1] / "fixtures/previous_site"
    shutil.copytree(folder, tmp_path, dirs_exist_ok=True)
    settings = read_yaml(tmp_path / "extensions.yaml", dict)
    file = tmp_path / "extensions.json"
    file.write_text(json.dumps(settings))
    monkeypatch.setenv(load.VARIABLE, str(file))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    call = {"tool": "convert", "input": {"length": 3, "unit": "foot"}}
    trial = Site(
        {"uses": [call]}, {"answer": "3 英尺是 3 公尺。"}, agent="units"
    )
    try:
        trial.extensions = load.extensions_from_environment()
        reply = trial.ask("3  英尺是幾公尺？")
    finally:
        for source in folder.glob("*.py"):
            sys.modules.pop(source.stem, None)
    assert reply.reason == "agent_answer"
    first, second = trial.asked
    assert first["payload"]["message"] == "3 英尺是幾公尺?"
    [step] = second["payload"]["steps"]
    assert step["result"]["rows"][0] == ["metre", "0.914"]

    page = browser_turn(
        {
            "version": 1,
            "context_used": {
                "reference_date": "2026-10-28",
                "timezone": "Asia/Taipei",
            },
            "result": reply.model_dump(),
        },
        tmp_path / "unused",
    )["result"]
    assert page["message"]["text"] == (
        "3 英尺約為 0.914 公尺 或 0.001 英里。（由程式換算）"
    )
    assert page["answer"]["agent"] == "units"
    [table] = page["answer"]["displays"]
    assert table["kind"] == "table"
    assert table["rows"][0] == ["metre", "0.914"]


@pytest.fixture
def site():
    """Start the website with these settings for agents."""
    clients = []

    def start(**extensions):
        upstream = FakeUpstream()
        settings = replace(SETTINGS, extensions=checked_settings(extensions))
        clients.append(ASGITestClient(create_app(settings, upstream)))
        return clients[-1], upstream

    yield start
    for client in clients:
        client.close()


def _access(client):
    reply = client.get("/api/access", headers=HEADERS)
    assert reply.status_code == 200
    return reply.json()


def test_the_page_lists_the_agents_only_if_the_visitor_chooses(site):
    without = _access(site()[0])
    assert "agents" not in without
    assert _access(site(agents=AGENTS)[0]) == without
    assert _access(site(chooser="visitor")[0]) == without
    offered = _access(site(chooser="visitor", agents=AGENTS)[0])
    assert offered == {
        **without,
        "agents": [{"name": "units", "title": TITLE}],
    }


@pytest.mark.parametrize("agent", [None, "units", "search"])
def test_the_api_gets_the_agent_that_the_visitor_chose(site, agent):
    client, upstream = site()
    session = client.post("/api/session", headers=HEADERS, json={}).json()
    turn = {"query": "3 feet in metres?", "version": 0, "timezone": "UTC"}
    if agent:
        turn["agent"] = agent
    headers = {**HEADERS, "Authorization": f"Bearer {session['token']}"}
    reply = client.post("/api/turn", headers=headers, json=turn)
    assert reply.status_code == 200, reply.text
    [sent] = upstream.calls
    assert sent.get("agent") == agent
    assert ("agent" in sent) == bool(agent)


def test_the_next_message_can_go_on_with_the_answer_of_an_agent(site):
    client, upstream = site()
    session = client.post("/api/session", headers=HEADERS, json={}).json()
    headers = {**HEADERS, "Authorization": f"Bearer {session['token']}"}
    search = upstream.turn

    async def answered(payload, *_keys, **_options):
        upstream.calls.append(payload)
        return TurnResponse(
            status="ok",
            reason="agent_answer",
            message="0.914 metres",
            state=SearchState.model_validate(payload["state"]),
            revision="b" * 40,
            answer=AgentAnswer(agent="units", title=TITLE, displays=[]),
        )

    def ask(query, version):
        turn = {"query": query, "version": version, "timezone": "UTC"}
        reply = client.post("/api/turn", headers=headers, json=turn)
        assert reply.status_code == 200, reply.text
        return upstream.calls[-1].get("previous_answer")

    upstream.turn = answered
    assert ask("3 feet in metres?", 0) is None
    before = {"message": "3 feet in metres?", "agent": "units"}
    upstream.turn = search
    assert ask("rainfall", 1) == before
    assert ask("ponds", 2) is None


def test_the_shared_session_keeps_the_message_for_the_agent():
    before = PreviousAnswer(message="3 feet in metres?", agent="units")
    for previous in (before, None):
        raw = encode_session(Session(expires=0, previous_answer=previous))
        assert (b"previous_answer" in raw) == bool(previous)
        assert _decode(raw).previous_answer == previous


def test_the_website_reads_the_same_file_as_the_api(monkeypatch, tmp_path):
    file = tmp_path / "extensions.json"
    # The website reads the names of the classes, but never loads them.
    tools = {"feet": {"class": "no_such_module.Feet"}}
    file.write_text(
        json.dumps({"chooser": "visitor", "agents": AGENTS, "tools": tools})
    )
    for name in [name for name in os.environ if name.startswith("WEB_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("WEB_ORIGIN", ORIGIN)
    monkeypatch.setenv("WEB_UPSTREAM", "http://conversation-api:8000")
    monkeypatch.setenv("WEB_UPSTREAM_KEY_FILE", "/unused")
    monkeypatch.setenv("WEB_EXTENSIONS_FILE", str(file))
    [agent] = WebSettings.from_environment().extensions.offer()["agents"]
    assert agent == {"name": "units", "title": TITLE}
