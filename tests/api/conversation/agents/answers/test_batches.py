"""Check the uses left, permitted batch size and final answer form."""

import pytest

from tests.api.conversation.fixtures.agents import (
    DONE,
    STEP,
    Site,
    Threads,
    echo,
    use,
)


@pytest.mark.parametrize(
    ("index", "limit"), [(0, 3), (1, 1)], ids=["first", "second"]
)
def test_a_later_use_can_read_a_result_and_spend_the_last_slot(index, limit):
    def follow(question):
        return use(str(question["steps"][0]["result"]))

    site = Site(use("zero", "hello"), follow, DONE, steps=3)
    assert site.ask().answer
    first, second, last = site.asked
    assert second["payload"]["steps"][0]["result"] == 0
    assert last["payload"]["steps"][-1]["input"] == {"word": "0"}
    request = site.asked[index]
    batch, answer = request["schema"]["anyOf"]
    uses = batch["properties"]["uses"]
    assert uses["minItems"] == 1
    assert uses["maxItems"] == limit
    assert len(uses["items"]["anyOf"]) == 4
    assert answer["required"] == ["answer"]
    assert request["payload"]["uses_left"] == limit
    assert last["schema"]["required"] == ["answer"]
    assert '"uses"' not in last["prompt"]


def test_only_the_first_uses_of_an_overlong_batch_run():
    Threads.seen.clear()
    call = {"tool": "threads", "input": {"word": "a"}}
    batch = {"uses": [echo("second"), call]}
    site = Site(use("first"), batch, DONE, steps=2)
    assert site.ask().answer
    assert [step["input"] for step in site.last_steps()] == [
        {"word": "first"},
        {"word": "second"},
    ]
    assert Threads.seen == []


def test_an_extra_reply_field_cannot_authorize_a_tool():
    Threads.seen.clear()
    call = {"tool": "threads", "input": {"word": "a"}}
    site = Site({"uses": [call], "answer": "Done"})
    assert site.ask().search
    assert Threads.seen == []


def test_only_repeats_lead_to_an_answer_only_form():
    site = Site(use("again"), use("again"), DONE)
    assert site.ask().answer
    assert len(site.last_steps()) == 1
    assert site.asked[-1]["schema"]["required"] == ["answer"]


def test_two_empty_results_do_not_stop_the_batch():
    site = Site(use("first", "known", "empty", "last"), DONE)
    reply = site.ask()
    assert [item.text for item in reply.answer.displays] == ["first", "last"]
    assert site.last_steps() == [
        {**echo("first"), "result": {"text": "first"}},
        {
            **echo("known"),
            "error": "the word is taken" + "x" * 483,
            "failure": "no_result",
        },
        {**echo("empty"), "error": "empty", "failure": "no_result"},
        {**echo("last"), "result": {"text": "last"}},
    ]


def test_the_last_step_offers_no_tool_so_the_agent_always_ends():
    Threads.seen.clear()
    call = {"tool": "threads", "input": {"word": "again"}}
    site = Site(use("one", "two"), {"uses": [call]}, steps=2)
    reply = site.ask()
    assert reply.answer is None
    assert reply.search
    assert site.operations().count(STEP) == 2
    assert Threads.seen == []
    last = site.asked[-1]["schema"]
    assert list(last["properties"]) == ["answer"]


@pytest.mark.parametrize(
    "reply",
    [
        [],
        {},
        {"answer": 3},
        echo("old"),
        {"uses": []},
        {"uses": [echo("a")], "answer": "both"},
        {"uses": [{"tool": "unknown", "input": {}}]},
        {"uses": [{"tool": ["echo"], "input": {}}]},
        {"uses": [{"tool": "echo"}]},
    ],
)
def test_after_a_reply_in_another_form_the_site_searches(reply):
    assert Site(reply).ask().search
