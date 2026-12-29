"""Check which calls can be repeated after a failure or timeout."""

from depositarai.api.conversation.agents.foreign_code import ThreadsBusyError
from tests.api.conversation.fixtures.agents import (
    DONE,
    Echo,
    Site,
    Threads,
    echo,
    use,
)


def test_repeats_cost_nothing_even_across_replies():
    Threads.seen.clear()
    call = {"tool": "threads", "input": {"word": "a"}}
    site = Site({"uses": [call, call]}, {"uses": [call, echo("b")]}, DONE)
    assert site.ask().answer
    assert Threads.seen.count("run apart") == 1
    assert [step["tool"] for step in site.last_steps()] == ["threads", "echo"]


def test_a_call_that_never_started_can_be_requested_again(monkeypatch):
    site = Site(use("again", "again"), use("again"), DONE, steps=2)
    threads = site.extensions.tools["echo"].threads
    run = threads.run

    async def busy_once(*args, **kwargs):
        monkeypatch.setattr(threads, "run", run)
        raise ThreadsBusyError

    monkeypatch.setattr(threads, "run", busy_once)
    [shown] = site.ask().answer.displays
    assert shown.text == "again"
    busy, success = site.last_steps()
    assert busy["failure"] == "busy"
    assert success["result"] == {"text": "again"}


def test_a_python_tool_that_acted_before_timeout_runs_once(monkeypatch):
    effects = []

    def act(self, request):
        effects.append(request.word)
        raise TimeoutError

    monkeypatch.setattr(Echo, "run", act)
    site = Site(use("a", "a"), use("a", "b"), DONE)
    assert site.ask().answer
    assert effects == ["a", "b"]
    site.replies.extend((use("a", "a"), use("a", "b"), DONE))
    assert site.ask().answer
    assert effects == ["a", "b", "a", "b"]
