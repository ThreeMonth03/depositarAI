"""Check the time reserved for searching after an agent runs."""

import asyncio
from unittest.mock import Mock

from depositarai.api.conversation import context
from depositarai.api.conversation.agents import answer as agents
from depositarai.api.conversation.scope import SCOPE_TIMEOUT_S
from depositarai.api.shared.admission import SEARCH_WAIT_SECONDS
from tests.api.conversation.fixtures.agents import (
    DONE,
    STEP,
    Hanging,
    Site,
    use,
)


def test_the_longest_waits_leave_time_for_the_agent_and_the_search():
    before = SEARCH_WAIT_SECONDS + SCOPE_TIMEOUT_S + agents.CHOOSE_S
    assert context.TURN_DEADLINE_S - before - agents.SEARCH_S == 20


def test_the_agent_step_cannot_borrow_the_search_reserve(monkeypatch):
    monkeypatch.setattr(context, "TURN_DEADLINE_S", agents.SEARCH_S + 2)
    monkeypatch.setattr("time.monotonic", lambda: 100.0)
    site = Site(DONE)
    assert site.ask().answer
    assert [t for op, _, t in site.calls if op == STEP] == [2]


def test_the_agent_keeps_its_share_even_on_a_long_turn(monkeypatch):
    monkeypatch.setattr(context, "TURN_DEADLINE_S", 200)
    now = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])

    def first(question):
        now[0] += agents.AGENT_S - 1
        return use("zero")

    site = Site(first, DONE)
    assert site.ask().answer
    assert [t for op, _, t in site.calls if op == STEP][-1] == 1


def test_after_a_long_wait_the_agent_leaves_time_for_the_search(monkeypatch):
    limits = []

    def timeout(seconds):
        assert seconds <= 20
        limits.append(asyncio.timeout(seconds))
        return limits[-1]

    def hang(_request):
        # The agent was asked, so its time can end now.
        limits[-1].reschedule(asyncio.get_running_loop().time() + 0.05)
        return {"uses": [{"tool": "hanging", "input": {}}]}

    monkeypatch.setattr(context, "TURN_DEADLINE_S", agents.SEARCH_S + 20)
    clock = Mock(timeout=timeout, CancelledError=asyncio.CancelledError)
    monkeypatch.setattr(agents, "asyncio", clock)
    monkeypatch.setattr(Hanging, "seconds", 30)
    site = Site(hang)
    try:
        reply = site.ask()
    finally:
        site.extensions.tools["hanging"].code.release.set()
    assert (reply.status, reply.answer) == ("ok", None)
    assert reply.search
