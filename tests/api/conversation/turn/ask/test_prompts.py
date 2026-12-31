"""Check prompt examples, notes and the arguments sent to the model."""

import json
import re
from unittest.mock import Mock

import pytest

from depositarai.api.conversation.planning import catalog_kinds
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import (
    REPLACE,
    Before,
    generate,
    planner_request,
    reply_schema,
)
from depositarai.api.conversation.turn.limits import LIMIT_ROLES
from depositarai.api.conversation.turn.mention_parts import numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.prompts import (
    COUNTS,
    DOUBTED,
    EARLIER,
    ENDS_LIMIT,
    LIMITS,
    OPEN_QUESTION,
    PROMPT,
    SECOND_TRY,
)
from depositarai.api.conversation.turn.reply import Reading, read_reply
from depositarai.api.conversation.turn.roles import (
    COUNT_KINDS,
    KINDS,
    OVERRULED_KINDS,
    ROLES,
    SEARCH_KINDS,
    has_condition,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.ollama import AnswerModelClient
from tests.api.conversation.fixtures.mentions import CLOCK
from tests.support.dataset_fixtures import with_usual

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
        (TERRACES, {}, LIMITS),
    ):
        pairs = re.findall(r"^([^{\n:]+)\n(\{.+?\})$", part, re.M | re.S)
        for message, reply in pairs:
            yield state, names, message, json.loads(reply.replace("\n", " "))


def test_prompt_is_short_and_defines_every_value():
    prompt = PROMPT + COUNTS + LIMITS
    assert len(prompt.splitlines()) < 130
    defined = set(re.findall(r"^- (\w+):", prompt, re.M))
    roles = {role for values in ROLES.values() for role in values}
    kinds = {*KINDS, REPLACE, *COUNT_KINDS}
    assert kinds | roles <= defined
    # "remove" is a role, too, so the text about limits explains its own.
    limits = re.findall(r"^- (\w+):", LIMITS, re.M)
    assert sorted(limits) == sorted(LIMIT_ROLES)


@pytest.mark.parametrize("example", list(prompt_examples()))
def test_prompt_examples_match_what_the_code_sends_and_accepts(example):
    state, shown, message, reply = example
    mentions = read_mentions(message, CLOCK)
    # The schema of the message itself must allow the reply.
    reading = Reading(catalog_kinds(state, list(shown)))
    # Only the examples about limits show an answer for each of them.
    schema = reply_schema(state, mentions, shown, query=message)
    answer = json.dumps(with_usual(reply, schema))
    read = read_reply(answer, message, state, mentions, shown, reading)
    kind = "refine" if reply["kind"] == REPLACE else reply["kind"]
    assert (read.kind, read.roles) == (kind, reply["roles"])
    # The program writes the subject, so an example has only the new words.
    subject = "梯田 " if reply["topic"] and reply["kind"] == "refine" else ""
    assert (read.topic or "") == subject + (reply["topic"] or "")


@pytest.mark.parametrize("example", list(prompt_examples()))
def test_each_condition_of_an_example_limits_the_search(example):
    state, _, message, reply = example
    mentions, roles = read_mentions(message, CLOCK), reply["roles"]
    # A count applies its conditions like a search.
    kind = "refine" if reply["kind"] in {"refine", REPLACE} else "new_search"
    applied = apply_roles(state, mentions, roles, reply["topic"], kind)
    limits = {key for key, role in roles.items() if role != "topic"}
    assert limits == {
        key for key, place in applied.placed.items() if place == "state"
    }
    for key, mention in numbered(mentions).items():
        if roles[key] in {"include", "also", "only"}:
            assert has_condition(applied.state, mention)


def test_the_tests_find_every_example():
    replies = (PROMPT + COUNTS + LIMITS).count('\n{"topic"')
    assert len(list(prompt_examples())) == replies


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
@pytest.mark.parametrize("state", [IBIS, SearchState(topic="朱鷺")])
@pytest.mark.parametrize("searches", [[], [TERRACES]], ids=["first", "later"])
def test_a_second_try_says_what_was_wrong(wrong, state, searches):
    planner = Mock(spec_set=AnswerModelClient)
    before = Before(searches=searches)
    request = planner_request("蛙類", state, (), {}, before=before)
    generate(planner, request.model_copy(update={"second_try": wrong}))
    ((prompt, message, _), _) = planner.generate.call_args
    limits = LIMITS if state == IBIS or searches else ""
    ends = ENDS_LIMIT if limits and wrong == "unchanged" else ""
    notes = limits + EARLIER * bool(searches) + SECOND_TRY[wrong] + ends
    assert prompt == PROMPT + notes
    assert message == request.message


def test_count_options_also_explain_counts_among_other_actions():
    request = planner_request(
        "How many of these?", IBIS, (), {}, allowed=catalog_kinds(IBIS, SHOWN)
    )
    planner = Mock(spec_set=AnswerModelClient)
    generate(planner, request)
    assert COUNTS in planner.generate.call_args.args[0]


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
    assert schema == reply_schema(IBIS, mentions, SHOWN, query="也要 CSV")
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
