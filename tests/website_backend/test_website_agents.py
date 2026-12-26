"""Agents on the website: who is offered, who is asked, and what is shown."""

import json
import os
from dataclasses import replace

import pytest

from depositarai.api.conversation.wire.agent_settings import checked_settings
from depositarai.api.conversation.wire.turn_replies import (
    AgentAnswer,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import PreviousAnswer, SearchState
from depositarai.website_backend.app import create_app
from depositarai.website_backend.redis_sessions import _decode
from depositarai.website_backend.sessions import Session, encode_session
from depositarai.website_backend.settings import WebSettings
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
