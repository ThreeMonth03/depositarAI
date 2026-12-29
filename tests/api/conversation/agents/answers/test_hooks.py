"""Check what happens when an agent answers or declines after using tools."""

from unittest.mock import Mock, patch

import pytest

from depositarai.api.conversation.agents import answer as agents
from depositarai.extension import Text
from tests.api.conversation.fixtures.agents import (
    DONE,
    HERE,
    Direct,
    Site,
    use,
)


def test_a_finished_tool_still_goes_through_answer():
    site = Site(use("hello"), **{"class": f"{HERE}.Direct"})
    reply = site.ask("How tall?")
    assert reply.message == "How tall? en ready echo hello"
    assert reply.answer.displays == [Text(text="hello")]
    assert len(site.asked) == 1


@pytest.mark.parametrize(
    "batch", [use("wait"), use("empty", "hello"), use("hello", "hello")]
)
def test_a_declined_or_failed_batch_asks_again(batch):
    site = Site(batch, DONE, **{"class": f"{HERE}.Direct"})
    site.ask()
    assert site.asked[-1]["payload"]["steps"]
    assert len(site.asked) == 2


def test_a_broken_hook_logs_its_name_and_asks_again(monkeypatch, caplog):
    def broken(self, turn):
        turn.steps[0].result["text"] = "changed"
        raise KeyError("private")

    monkeypatch.setattr(Direct, "after_tools", broken)
    site = Site(use("hello"), DONE, **{"class": f"{HERE}.Direct"})
    reply = site.ask("How tall?")
    assert reply.message == "How tall? en Here you are. echo hello"
    assert site.last_steps()[0]["result"] == {"text": "hello"}
    assert "after_tools" in caplog.text
    assert "KeyError" in caplog.text
    assert "private" not in caplog.text


def test_a_hook_that_takes_all_the_time_leads_to_a_search(monkeypatch):
    """The method answer must not start without any time left."""
    now = [agents.time.monotonic()]

    def slow(self, turn):
        now[0] += agents.CHECK_S
        return "ready"

    monkeypatch.setattr(Direct, "after_tools", slow)
    monkeypatch.setattr(Direct, "answer", Mock(side_effect=AssertionError))
    site = Site(use("hello"), **{"class": f"{HERE}.Direct"})
    with patch.object(agents, "time", Mock(monotonic=lambda: now[0])):
        assert site.ask().search
    Direct.answer.assert_not_called()


def test_the_check_can_refuse_a_direct_answer():
    site = Site(use("a", "b"), **{"class": f"{HERE}.Direct"})
    assert site.ask().search
    assert len(site.asked) == 1


def test_the_own_check_gets_the_message_its_language_and_the_steps():
    strict = {"class": f"{HERE}.Strict"}
    site = Site(use("hello"), DONE, **strict)
    assert site.ask("How tall?").message == (
        "How tall? en Here you are. echo hello"
    )
    assert site.asked[0]["payload"]["language"] == "en"
    site.replies.extend((use("hello"), DONE))
    assert (
        site.ask("這有多高").message == "這有多高 zh Here you are. echo hello"
    )
    assert site.asked[0]["payload"]["language"] == "zh"


def test_a_custom_agent_can_only_check_a_text_reply():
    site = Site({"answer": 3}, **{"class": f"{HERE}.Knows"})
    assert site.ask().search


@pytest.mark.parametrize("name", ["Strict", "Empty"])
def test_an_agent_can_refuse_the_reply_of_its_model(name):
    assert Site(DONE, **{"class": f"{HERE}.{name}"}).ask().search
