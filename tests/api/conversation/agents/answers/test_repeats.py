"""Check which calls can be repeated after a failure or timeout."""

from pydantic import Field

from depositarai.api.conversation.agents.foreign_code import ThreadsBusyError
from depositarai.extension import Form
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


def test_a_default_written_out_is_the_same_call(monkeypatch):
    class Place(Form):
        name: str
        radius: int = 5

    class Input(Form):
        place: Place
        days: list[int] = Field(default_factory=list)

    seen = []

    def act(self, request):
        seen.append((request.place.radius, request.days))

    monkeypatch.setattr(Echo, "Input", Input)
    monkeypatch.setattr(Echo, "run", act)
    short = {"place": {"name": "Pond"}}
    long = {"place": {"name": "Pond", "radius": 5}, "days": []}
    calls = [
        {"tool": "echo", "input": given}
        for given in (short, long, {**short, "days": [1]})
    ]
    for first, second in (calls[:2], calls[1::-1]):
        site = Site({"uses": [first]}, {"uses": [second]}, DONE)
        assert site.ask().answer
        assert seen == [(5, [])]
        seen.clear()
    site = Site({"uses": calls}, DONE)
    assert site.ask().answer
    assert seen == [(5, []), (5, [1])]
