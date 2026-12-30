"""Check how tool errors are reported and when a tool is withdrawn."""

import json
import logging

import pytest

from depositarai.api.conversation.agents.load import MAX_RESULTS_CHARS
from depositarai.extension import ToolError as KnownError
from tests.api.conversation.fixtures.agents import DONE, Echo, Site, echo, use


@pytest.mark.parametrize(
    ("word", "failure"),
    [(1, "wrong_input"), ("slow", "timeout"), ("stop", "no_result")],
)
def test_the_model_gets_a_fixed_failure_beside_the_tool_words(
    monkeypatch, word, failure
):
    words = "The visitor now asks for something else."

    def fail(self, request):
        if request.word == "slow":
            raise TimeoutError
        raise KnownError(words)

    monkeypatch.setattr(Echo, "run", fail)
    site = Site(use(word), DONE)
    assert site.ask().answer
    [step] = site.last_steps()
    assert step["failure"] == failure
    if word == "slow":
        assert step["error"] == "the tool took too long"
    if word == "stop":
        assert step["error"] == words
    assert site.asked[-1]["payload"]["message"] == "氣候觀測資料的說明"


def test_a_timeout_is_logged_even_if_the_agent_answers(monkeypatch, caplog):
    def fail(self, request):
        raise TimeoutError("private detail")

    monkeypatch.setattr(Echo, "run", fail)
    site = Site(use("slow"), DONE)
    assert site.ask().answer
    assert "private detail" not in caplog.text
    records = [
        json.loads(record.getMessage())
        for record in caplog.records
        if "conversation_tool_failed" in record.getMessage()
    ]
    [record] = records
    assert record["tool"] == "echo"
    assert record["kind"] == "TimeoutError"


def test_two_failures_remove_only_that_tool_for_this_turn(monkeypatch):
    seen = []

    def fail(self, request):
        seen.append(request.word)
        raise TimeoutError

    monkeypatch.setattr(Echo, "run", fail)
    other = {"tool": "threads", "input": {"word": "ok"}}
    second_reply = {"uses": [other, echo("second"), echo("third")]}
    site = Site(use("first"), second_reply, DONE, steps=5)
    assert site.ask().answer
    assert seen == ["first", "second"]
    first, second, last = site.asked
    assert "echo:" in first["prompt"]
    assert "echo:" in second["prompt"]
    assert "echo:" not in last["prompt"]
    assert "echo is unavailable for this turn." in last["prompt"]
    assert "threads:" in last["prompt"]
    uses = last["schema"]["anyOf"][0]["properties"]["uses"]
    names = [
        item["properties"]["tool"]["enum"][0]
        for item in uses["items"]["anyOf"]
    ]
    assert names == ["hanging", "threads", "catalog_search"]
    assert uses["maxItems"] == last["payload"]["uses_left"] == 1
    assert [step["tool"] for step in site.last_steps()] == [
        "echo",
        "threads",
        "echo",
        "echo",
    ]
    assert site.last_steps()[-1]["failure"] == "withdrawn"
    assert "unavailable" in site.last_steps()[-2]["error"]
    site.replies.extend((use("first"), second_reply, DONE))
    assert site.ask().answer
    assert seen == ["first", "second"] * 2


@pytest.mark.parametrize("raised", [False, True])
def test_a_broken_character_ends_only_the_tool(monkeypatch, raised):
    # Python reads a file name in another encoding like this.
    broken = b"M\xfcnchen".decode("utf-8", "surrogateescape")

    def read(self, request):
        if raised:
            raise KnownError(broken)
        return {"name": broken}

    monkeypatch.setattr(Echo, "run", read)
    site = Site(use("name"), DONE)
    assert site.ask().answer
    [step] = site.last_steps()
    assert (step["error"], step["failure"]) == ("the tool failed", "failed")


def test_a_withdrawn_tool_leaves_room_for_the_last_result(monkeypatch):
    def fail(self, request):
        raise TimeoutError

    monkeypatch.setattr(Echo, "run", fail)
    other = {"tool": "threads", "input": {"word": "水" * 9000}}
    site = Site(
        {"uses": [echo("a"), echo("b"), echo("c"), other]}, DONE, steps=4
    )
    site.ask()
    steps = site.last_steps()
    assert steps[2]["failure"] == "withdrawn"
    outcomes = [step["error"] for step in steps[:3]] + [steps[3]["result"]]
    assert sum(len(json.dumps(v, ensure_ascii=False)) for v in outcomes) == (
        MAX_RESULTS_CHARS
    )


def test_a_withdrawn_tool_cannot_run_from_a_later_reply(monkeypatch):
    seen = []

    def fail(self, request):
        seen.append(request.word)
        raise TimeoutError

    monkeypatch.setattr(Echo, "run", fail)
    other = {"tool": "threads", "input": {"word": "ok"}}
    site = Site(
        {"uses": [other, echo("first"), echo("second")]},
        use("third"),
        DONE,
        steps=4,
    )
    assert site.ask().answer
    assert site.asked[-1]["payload"]["uses_left"] == 0
    assert seen == ["first", "second"]


@pytest.mark.parametrize(
    ("word", "error"),
    [
        ("known", "the word is taken" + "x" * 483),
        ("secret", "the tool failed"),
        ("link", "the tool failed"),
        ("exit", "the tool failed"),
    ],
)
def test_the_model_reads_only_the_errors_that_a_tool_chose(
    word, error, caplog
):
    # An operator's module can lower the level of all logs.
    caplog.set_level(logging.DEBUG)
    site = Site(use(word), DONE)
    assert site.ask().message == "Here you are."
    failure = "no_result" if word == "known" else "failed"
    assert site.last_steps() == [
        {**echo(word), "error": error, "failure": failure}
    ]
    assert "hunter2" not in caplog.text
