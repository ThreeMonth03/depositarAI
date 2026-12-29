"""Check the language, local time and earlier answer sent to an agent."""

import pytest

from tests.api.conversation.fixtures.agents import (
    CHOOSE,
    DONE,
    HERE,
    SHOWN,
    Site,
    use,
)
from tests.support.dataset_fixtures import IDS


@pytest.mark.parametrize(
    ("query", "locale", "language"),
    [("這有多高", "en", "en"), ("How tall?", "zh-TW", "zh")],
    ids=["english-page", "chinese-page"],
)
def test_the_agent_uses_the_page_language_for_its_reply(
    query, locale, language
):
    site = Site(DONE)
    site.ask(query, locale=locale)
    assert site.asked[0]["payload"]["language"] == language


def test_the_choice_and_the_agent_know_what_was_before():
    site = Site(use("hello"), DONE, **{"class": f"{HERE}.Follows"})
    before = {"message": "How tall is it?", "agent": "helper"}
    reply = site.ask(
        "and in feet?",
        state=SHOWN,
        previous_dataset_ids=IDS[:3],
        previous_answer=before,
    )
    assert reply.answer.agent == "helper"
    assert reply.message == "How tall is it?"
    asked = [given for name, given, _ in site.calls if name == CHOOSE]
    # The words, the keys and their order are those that we measured.
    assert [*asked[0]["payload"].items()] == [
        ("message", "and in feet?"),
        ("search", "ponds"),
        ("shown", 3),
        ("previous", before),
    ]
    assert "\n- helper: Somebody needs help.\n\nJudge" in asked[0]["prompt"]
    assert asked[0]["schema"] == {
        "type": "object",
        "properties": {
            "agent": {"type": "string", "enum": ["search", "helper"]}
        },
        "required": ["agent"],
        "additionalProperties": False,
    }
    assert all(step["payload"]["previous"] == before for step in site.asked)


@pytest.mark.parametrize(
    ("zone", "now"),
    [
        ("Asia/Taipei", "Friday 2026-12-25 07:30 (Asia/Taipei)"),
        # The same moment is another day elsewhere.
        ("America/New_York", "Thursday 2026-12-24 18:30 (America/New_York)"),
        (None, None),
    ],
)
def test_the_agent_knows_the_day_of_the_visitor(zone, now):
    site = Site(use("hello"), DONE, **{"class": f"{HERE}.Knows"})
    stamp = "2026-12-24T23:30:12.345Z"
    clock = {"reference_time": stamp, "timezone": zone} if zone else None
    reply = site.ask("Is it open?", context=clock)
    assert [step["payload"]["now"] for step in site.asked] == [now, now]
    assert "now the visitor's local date and time" in site.asked[0]["prompt"]
    assert reply.message == f"now: {now or ''}".strip()
    # The question who gets the message is the one that we measured.
    [chosen] = [given for name, given, _ in site.calls if name == CHOOSE]
    assert "now" not in chosen["payload"]
