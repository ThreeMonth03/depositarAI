"""Check a catalog name in a message that may also end or keep a limit."""

import json

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import (
    REPLACE,
    planner_request,
    reply_schema,
)
from depositarai.api.conversation.turn.mention_parts import numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.reply import read_reply
from depositarai.api.conversation.wire.types import SearchState

LABS = ("Moon Lab", "East Lab")
PUBLISHER, LANGUAGE = "dataset publisher", "dataset language"
MOON = {"mode": "any", "include": ["Moon Lab"], "exclude": []}
EAST = {**MOON, "include": ["East Lab"]}
WITHOUT_MOON = {**MOON, "include": [], "exclude": ["Moon Lab"]}
TIDES = SearchState.model_validate(
    {
        "topic": "tides",
        "time": {"start": "2019", "end": "2019"},
        "publisher": MOON,
        "language": {"include": ["zho"]},
    }
)


def read(query):
    return read_mentions(query, publisher_labels=LABS)


def asked(query, state=TIDES):
    schema = reply_schema(state, read(query), {}, query=query)
    properties = schema["properties"]
    return {*properties.get("limits", {}).get("required", [])}


def applied(query, role, limits, *, state=TIDES, **reply):
    """Give the only name of the message this role, and answer each limit.

    A kept name of the search has no number, and so no role.
    """
    found = read(query)
    raw = {
        "topic": None,
        "kind": "refine",
        **reply,
        "roles": {
            key: role
            for key, item in numbered(found).items()
            if item.field == "publisher" and role
        },
        "limits": dict.fromkeys(asked(query, state), "keep") | limits,
    }
    plan = read_reply(json.dumps(raw), query, state, found, {})
    return apply_roles(
        state, plan.mentions, plan.roles, plan.topic, plan.kind, plan.limits
    )


def searched(query, role, limits, **reply):
    return applied(query, role, limits, **reply).state


@pytest.mark.parametrize("role", ["topic", "unsure", "only"])
def test_a_name_in_the_subject_neither_ends_nor_keeps_a_limit(role):
    """Its own field follows the answer, as if the name had no number."""
    history = {"kind": "new_search", "topic": "history of East Lab"}
    query = "Now the history of East Lab, filters as they were"
    kept = searched(query, role, {}, **history)
    assert kept == TIDES.updated({"topic": history["topic"]})

    query = "Now the history of East Lab, whoever made the data"
    left = searched(query, role, {PUBLISHER: "remove"}, **history)
    assert left == kept.updated({"publisher": None})


@pytest.mark.parametrize("answer", ["keep", "remove"])
@pytest.mark.parametrize(
    ("query", "role", "publisher"),
    [
        ("And from East Lab, let the years go", "only", EAST),
        ("Not from Moon Lab, let the years go", "exclude", WITHOUT_MOON),
        ("Not from Moon Lab, let the years go", "remove", None),
    ],
)
def test_a_name_that_is_a_condition_settles_its_own_limit(
    query, role, publisher, answer
):
    found = searched(query, role, {PUBLISHER: answer, "period": "remove"})
    assert found == TIDES.updated({"publisher": publisher, "time": None})


@pytest.mark.parametrize("kind", [REPLACE, "new_search"])
def test_a_settled_limit_does_not_make_the_answers_differ(kind):
    """The others only repeat the kind, so they don't count."""
    others = "keep" if kind == REPLACE else "remove"
    settled = "remove" if kind == REPLACE else "keep"
    limits = {"period": others, LANGUAGE: others, PUBLISHER: settled}
    query = "Change the topic to eels, from East Lab"
    found = searched(query, "only", limits, kind=kind, topic="eels")
    assert found == SearchState.model_validate(
        {"topic": "eels", "publisher": EAST}
    )


def test_a_name_alone_does_not_settle_its_limit_yet():
    query = "East Lab"
    assert asked(query) == {"period", PUBLISHER, LANGUAGE}
    only = SearchState.model_validate({"topic": "tides", "publisher": MOON})
    assert asked(query, only) == {PUBLISHER}
    assert planner_request(query, only, read(query), {}).limits
    # The name has words of the message that nothing has read yet.
    assert asked("East Lab, keep everything else", only) == {PUBLISHER}
    # These words ask for the publisher, so nothing is open.
    assert asked("published by East Lab, please", only) == set()


@pytest.mark.parametrize("answer", ["keep", "remove"])
@pytest.mark.parametrize("topic", [None, "eels"])
def test_an_unsure_name_ends_nothing_and_gets_a_notice(answer, topic):
    """It says nothing clear about its own limit, but the period still ends."""
    query = "Eels by East Lab, let the years go"
    limits = {PUBLISHER: answer, "period": "remove"}
    reply = {"topic": topic, "kind": REPLACE if topic else "refine"}
    found = applied(query, "unsure", limits, **reply)
    changes = {"topic": topic or "tides", "time": None}
    assert found.state == TIDES.updated(changes)
    assert any("East Lab" in text for text in found.notices)


@pytest.mark.parametrize(
    ("query", "role", "reply", "changes"),
    [
        (
            "history of East Lab, keep everything else",
            "topic",
            {"kind": REPLACE, "topic": "history of East Lab"},
            {"topic": "history of East Lab"},
        ),
        (
            "from East Lab, keep everything else",
            "only",
            {},
            {"publisher": EAST},
        ),
    ],
)
def test_the_rest_stays_beside_a_name(query, role, reply, changes):
    wrong = dict.fromkeys(asked(query), "remove")
    assert searched(query, role, wrong, **reply) == TIDES.updated(changes)


@pytest.mark.parametrize("answer", ["keep", "remove"])
@pytest.mark.parametrize("role", ["unsure", "topic", "also"])
def test_a_kept_name_that_the_search_does_not_have(role, answer):
    """Only as a part of the subject does it leave the publisher open."""
    query = "Keep East Lab, change to eels, let the years go"
    assert asked(query) == {"period", LANGUAGE, PUBLISHER}
    reply = {"kind": REPLACE, "topic": "eels"}
    limits = {"period": "remove", PUBLISHER: answer}
    found = applied(query, role, limits, **reply)
    publisher = None if (role, answer) == ("topic", "remove") else MOON
    if role == "also":
        both = [*MOON["include"], *EAST["include"]]
        publisher = {**MOON, "include": both}
    changes = {"topic": "eels", "time": None, "publisher": publisher}
    assert found.state == TIDES.updated(changes)
    assert any("East Lab" in text for text in found.notices) == (
        role == "unsure"
    )


def test_a_kept_name_of_the_search_settles_its_limit():
    query = "Keep Moon Lab, let the years go"
    assert asked(query) == {"period", LANGUAGE}
    # An earlier search of another publisher leaves the question open.
    eels = SearchState.model_validate({"topic": "eels", "publisher": EAST})
    schema = reply_schema(TIDES, read(query), {}, query=query, earlier=[eels])
    limits = schema["properties"]["limits"]["required"]
    assert {*limits} == {"period", LANGUAGE, PUBLISHER}


def test_a_kept_name_makes_the_end_of_all_others_a_mistake():
    query = "Keep Moon Lab, let the years go"
    ended = {"period": "remove"}
    assert searched(query, None, ended) == TIDES.updated({"time": None})
    assert searched(query, None, ended | {LANGUAGE: "remove"}) == TIDES


def test_a_name_alone_ends_nothing_else():
    limits = {"period": "remove"}
    found = searched("East Lab", "only", limits)
    assert found == TIDES.updated({"publisher": EAST})


@pytest.mark.parametrize("role", ["only", "topic"])
def test_a_limit_ends_beside_a_name_and_the_rest(role):
    query = "Only from East Lab, let the years go, keep everything else"
    found = searched(query, role, {"period": "remove"})
    left = TIDES.updated({"time": None})
    if role == "only":
        left = left.updated({"publisher": EAST})
    assert found == left
