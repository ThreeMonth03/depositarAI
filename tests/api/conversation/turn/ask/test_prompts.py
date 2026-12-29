"""Check prompt examples, notes and the arguments sent to the model."""

import json
import re
from unittest.mock import Mock

import pytest

from depositarai.api.conversation.planning import catalog_kinds
from depositarai.api.conversation.turn.ask import (
    REPLACE,
    Before,
    Reading,
    generate,
    planner_request,
    read_reply,
    reply_schema,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.prompts import (
    COUNTS,
    DOUBTED,
    OPEN_QUESTION,
    PROMPT,
    SECOND_TRY,
)
from depositarai.api.conversation.turn.roles import (
    COUNT_KINDS,
    KINDS,
    OVERRULED_KINDS,
    ROLES,
    SEARCH_KINDS,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.ollama import AnswerModelClient
from tests.api.conversation.fixtures.mentions import CLOCK

from .fixtures import IBIS, SHOWN

TERRACES = SearchState.model_validate(
    {
        "topic": "梯田",
        "time": {"start": "2019", "end": "2019"},
        "formats": {"include": ["PDF"]},
    }
)


def prompt_examples():
    """Yield the search in force, the titles, the message and the reply."""
    examples = PROMPT.partition("Messages and their replies.")[2]
    before, _, after = examples.partition("With a search in force")
    titles = re.findall(r"(\d): ([^,:]+)", after.partition(":\n")[0])
    shown = {int(number): title for number, title in titles}
    first, _, followup = COUNTS.partition("With a search in force")
    for state, names, part in (
        (SearchState(), {}, before),
        (TERRACES, shown, after),
        (SearchState(), {}, first),
        (SearchState(topic="潮汐"), shown, followup),
    ):
        pairs = re.findall(r"^([^{\n:]+)\n(\{.+?\})$", part, re.M | re.S)
        for message, reply in pairs:
            yield state, names, message, json.loads(reply.replace("\n", " "))


def test_prompt_is_short_and_defines_every_value():
    assert len((PROMPT + COUNTS).splitlines()) < 120
    defined = set(re.findall(r"^- (\w+):", PROMPT + COUNTS, re.M))
    roles = {role for values in ROLES.values() for role in values}
    assert {*KINDS, REPLACE, *COUNT_KINDS} | roles <= defined


@pytest.mark.parametrize("example", list(prompt_examples()))
def test_prompt_examples_match_what_the_code_sends_and_accepts(example):
    state, shown, message, reply = example
    mentions = read_mentions(message, CLOCK)
    # The schema of the message itself must allow the reply.
    reading = Reading(catalog_kinds(state, list(shown)))
    read = read_reply(
        json.dumps(reply), message, state, mentions, shown, reading
    )
    kind = "refine" if reply["kind"] == REPLACE else reply["kind"]
    assert (read.kind, read.roles) == (kind, reply["roles"])
    # The program writes the subject, so an example has only the new words.
    subject = "梯田 " if reply["topic"] and reply["kind"] == "refine" else ""
    assert (read.topic or "") == subject + (reply["topic"] or "")


def test_prompt_shows_every_kind_of_search_in_both_languages():
    # A kind shown in one language only would be chosen by language.
    shown = {
        (state.has_search, reply["kind"], message.isascii())
        for state, _, message, reply in prompt_examples()
        if reply["kind"] in SEARCH_KINDS
    }
    assert shown == {
        (True, kind, ascii_only)
        for kind in SEARCH_KINDS
        for ascii_only in (True, False)
    } | {(False, "new_search", True), (False, "new_search", False)}


@pytest.mark.parametrize("wrong", [*SECOND_TRY])
def test_a_second_try_says_what_was_wrong(wrong):
    planner = Mock(spec_set=AnswerModelClient)
    request = planner_request("蛙類", IBIS, (), {})
    generate(planner, request.model_copy(update={"second_try": wrong}))
    ((prompt, message, _), _) = planner.generate.call_args
    assert prompt == PROMPT + SECOND_TRY[wrong]
    assert message == request.message


@pytest.mark.parametrize("allowed", [KINDS, OVERRULED_KINDS])
def test_only_a_doubted_message_gets_the_note_about_unsafe(allowed):
    planner = Mock(spec_set=AnswerModelClient)
    request = planner_request("竊盜", SearchState(), (), {}, allowed=allowed)
    generate(planner, request)
    ((prompt, _, _), _) = planner.generate.call_args
    note = DOUBTED if allowed == OVERRULED_KINDS else ""
    assert prompt == PROMPT + note


@pytest.mark.parametrize("question", [None, "第幾期有這個地區？"])
def test_asks_through_the_planner_with_a_constrained_reply(question):
    planner = Mock(spec_set=AnswerModelClient)
    mentions = read_mentions("也要 CSV")
    request = planner_request(
        "也要 CSV", IBIS, mentions, SHOWN, before=Before(question)
    )
    assert generate(planner, request) is planner.generate.return_value
    ((prompt, message, schema), options) = planner.generate.call_args
    # The prompt explains an open question only in the turn that has one.
    assert prompt == PROMPT + (OPEN_QUESTION if question else "")
    assert json.loads(message)["message"] == "也要 CSV"
    assert json.loads(message).get("open_question") == question
    assert schema == reply_schema(IBIS, mentions, SHOWN)
    roles = schema["properties"]["roles"]
    assert roles["additionalProperties"] is False
    assert roles["required"] == ["1"]
    assert roles["properties"]["1"]["enum"] == [
        "unsure",
        "also",
        "only",
        "topic",
    ]
    # A blank assistant turn would stop the model from thinking first.
    assert options == {"think": "low"}
