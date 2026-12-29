"""Check the answer, displays and search state returned to the visitor."""

import pytest

from tests.api.conversation.fixtures.agents import DONE, SHOWN, Site, use


def test_the_script_must_match_every_agent_request():
    with pytest.raises(pytest.fail.Exception, match="Unexpected agent"):
        Site(use("hello")).ask()
    with pytest.raises(AssertionError, match="Unused agent replies"):
        Site(DONE, DONE).ask()


def test_configured_title_is_kept_as_validated():
    title = {"en": " ", "zh": "幫手"}
    reply = Site(DONE, title=title).ask()
    assert reply.reason == "agent_answer"
    assert reply.answer.title.model_dump() == title


def test_an_agent_answers_and_the_search_in_force_stays():
    site = Site(use("table", "hello"), DONE)
    site.scope = {"decision": "out_of_scope"}
    reply = site.ask(state=SHOWN)
    assert (reply.status, reply.reason) == ("ok", "agent_answer")
    assert reply.message == "Here you are."
    assert reply.search is None
    assert reply.state.topic == "ponds"
    assert reply.answer.title.en == "Helper"
    table, text = reply.answer.displays
    assert table.rows == [["1", "2.5"]]
    assert text.text == "hello"
    question = site.asked[-1]["payload"]
    assert len(site.asked) == 2
    assert question["search"] == "ponds"
    assert question["steps"][0] == {
        "tool": "echo",
        "input": {"word": "table"},
        "result": {"columns": ["a", "b"], "rows": [["1", "2.5"]]},
    }
    assert "conversation_plan" not in site.operations()


def test_the_page_shows_only_the_last_four_displays():
    site = Site(use("a", "b", "c", "d", "e"), DONE, steps=5)
    reply = site.ask()
    assert len(site.last_steps()) == 5
    assert [item.text for item in reply.answer.displays] == list("bcde")
    assert "last 4" in site.asked[-1]["prompt"]


def test_the_answer_has_no_signs_that_nobody_sees():
    reply = Site({"answer": "Here\u202e you\x00 are."}).ask()
    assert reply.message == "Here you are."


def test_a_table_can_grow_after_its_checks():
    [table] = Site(use("later"), DONE).ask().answer.displays
    assert table.rows == [["1"]]


def test_the_search_in_force_adds_nothing_to_an_answer():
    csv = {"include": ["CSV"]}
    reply = Site(DONE).ask(
        "calculate the average", state={**SHOWN, "formats": csv}
    )
    assert reply.answer
    assert not (reply.followup_notice or reply.notices or reply.changes)


@pytest.mark.parametrize(
    ("message", "language", "words"),
    [
        ("Can you help?", "en", "I can't answer that."),
        ("你能幫忙嗎？", "zh", "我無法回答這個問題。"),
    ],
)
def test_the_first_reply_can_say_no_tool_helps(message, language, words):
    site = Site({"answer": words})
    assert site.ask(message).message == words
    [request] = site.asked
    assert request["payload"]["language"] == language
    assert request["payload"]["steps"] == []
