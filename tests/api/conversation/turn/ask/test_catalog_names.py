"""Check when a catalog name in the topic of a plan is no filter."""

import json

import pytest

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import planner_slots
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.reply import Reading, read_reply
from depositarai.api.conversation.wire.types import SearchState

PUBLISHERS = ("Moon Lab", "East Lab", "Water", "海星研究所", "甲院")


def conditions(query, topic, role="include", own_topic=False, **filters):
    """Read a plan that gives this role to every name of the message."""
    state = SearchState.model_validate(filters)
    found = read_mentions(query, publisher_labels=PUBLISHERS)
    roles = {
        number: role if item.field != "time" else "include"
        for number, item in planner_slots(found, state).items()
    }
    raw = json.dumps({"topic": topic, "kind": "new_search", "roles": roles})
    reading = Reading(own_topic=own_topic)
    reply = read_reply(raw, query, state, found, {}, reading)
    names = [item.text for item in reply.mentions]
    return dict(zip(names, reply.roles.values(), strict=True))


@pytest.mark.parametrize(
    ("query", "topic", "expected"),
    [
        # The name is a part of the subject.
        ("history of Moon Lab", "history of Moon Lab", {}),
        ("海星研究所的歷史", "海星研究所的歷史", {}),
        ("臺灣的中文教學現況", "中文教學現況", {}),
        ("moon lab staff numbers", "Moon Lab staff", {}),
        ("Moon Lab or East Lab history", "Moon Lab or East Lab history", {}),
        ("甲院或海星研究所的沿革", "甲院或海星研究所的沿革", {}),
        # The name says who published the data, or in which language.
        ("tides by Moon Lab", "tides", {"Moon Lab": "include"}),
        ("氣溫，英文版", "氣溫", {"英文": "include"}),
        (
            "tides by Moon Lab or East Lab",
            "tides",
            {"Moon Lab or East Lab": "include"},
        ),
        # Each name counts for itself, and only as a whole word.
        ("water levels by Moon Lab", "water levels", {"Moon Lab": "include"}),
        ("waterfalls by Water", "waterfalls", {"Water": "include"}),
        # The message has only conditions, so the topic just repeats them.
        ("Moon Lab", "Moon Lab", {"Moon Lab": "include"}),
        (
            "海星研究所的資料",
            "海星研究所的資料",
            {"海星研究所": "include"},
        ),
        # These words ask for the publisher, whatever the topic says.
        (
            "tides published by Moon Lab",
            "tides published by Moon Lab",
            {"published by Moon Lab": "include"},
        ),
        ("tides by Moon Lab", None, {"Moon Lab": "include"}),
        # Another condition keeps its own rules.
        ("floods of 2020", "floods of 2020", {"2020": "include"}),
    ],
)
def test_the_topic_of_a_plan_decides_about_a_name(query, topic, expected):
    assert conditions(query, topic) == expected


def test_a_licence_keeps_its_role_if_the_topic_repeats_it():
    """No bare name offers it, so its role is no guess about a word."""
    query = "可以商用的水質資料"
    for topic in (query, "水質"):
        assert conditions(query, topic) == {"可以商用": "include"}
        assert conditions(query, topic, "topic") == {"可以商用": "topic"}


@pytest.mark.parametrize(
    ("query", "topic", "expected"),
    [
        ("history of Moon Lab", "history of Moon Lab", {}),
        ("Moon Lab", "Moon Lab", {}),
        # No topic has the name, so a notice must tell that nothing uses it.
        ("tides by Moon Lab", "tides", {"Moon Lab": "unsure"}),
        ("tides by Moon Lab", None, {"Moon Lab": "unsure"}),
        ("Moon Lab", None, {"Moon Lab": "unsure"}),
    ],
)
def test_an_unsure_name_is_a_word_only_in_the_topic(query, topic, expected):
    assert conditions(query, topic, "unsure") == expected


@pytest.mark.parametrize(
    ("query", "topic", "expected"),
    [
        ("English lessons in English", "English lessons", "unsure"),
        ("中文教學的中文教材", "中文教學", "unsure"),
        ("中文教學的中文教材", "中文教學的中文教材", None),
    ],
)
def test_a_topic_explains_a_name_only_as_often_as_it_has_it(
    query, topic, expected
):
    for role in ("include", "unsure"):
        (*given,) = conditions(query, topic, role).values()
        assert given == ([expected] if expected else [])


@pytest.mark.parametrize(
    ("query", "topic", "subject", "name"),
    [
        (
            "Budgets for East Lab from East Lab",
            "Budgets for East Lab",
            "Budgets for East Lab",
            "East Lab",
        ),
        ("介紹中文的書，中文版", "介紹中文的書", "介紹中文的書", "中文"),
        # A refused name is no part of the subject.
        ("不要甲院的潮位", "甲院的潮位", "潮位", "甲院"),
    ],
)
def test_the_subject_keeps_its_name_beside_a_notice(
    query, topic, subject, name
):
    found = read_mentions(query, publisher_labels=PUBLISHERS)
    raw = {"topic": topic, "kind": "new_search", "roles": {"1": "unsure"}}
    reply = read_reply(json.dumps(raw), query, SearchState(), found, {})
    applied = apply_roles(
        SearchState(), reply.mentions, reply.roles, reply.topic, reply.kind
    )
    assert applied.state == SearchState(topic=subject)
    assert [item.text for item in applied.named] == [name]


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("日文和英文的教材，不要英文版", "日文和英文的教材"),
        (
            "English and Japanese lessons, no English",
            "English and Japanese lessons",
        ),
    ],
)
def test_a_subject_keeps_a_language_that_the_message_refuses(query, topic):
    found = read_mentions(query)
    roles = {"1": "topic", "2": "exclude"}
    raw = {"topic": topic, "kind": "new_search", "roles": roles}
    reply = read_reply(json.dumps(raw), query, SearchState(), found, {})
    applied = apply_roles(
        SearchState(), reply.mentions, reply.roles, reply.topic, reply.kind
    )
    assert applied.state.topic == topic
    assert applied.state.language.exclude == ["eng"]


def test_the_other_conditions_get_their_numbers_before_a_name():
    formats = "CSV, PDF, KML, JSON, GPX, XLSX, ZIP, ODS, PNG, TIFF, TXT"
    roles = conditions(f"tides in English, {formats}, CC BY", "tides")
    assert roles.pop("English") == "unsure"
    assert {*roles.values()} == {"include"}
    assert "CC BY" in roles


def test_an_unsure_name_stays_in_a_topic_that_is_the_message():
    query = "tides by Moon Lab"
    for topic in ("glaciers", None):
        assert conditions(query, topic, "unsure", own_topic=True) == {}
    assert conditions(query, "tides", own_topic=True) == {
        "Moon Lab": "include"
    }


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("tides not from Moon Lab", "Moon Lab"),
        ("不要海星研究所的潮位", "海星研究所"),
    ],
)
def test_an_exclusion_stays_one_with_the_name_in_the_topic(query, name):
    assert conditions(query, query, "exclude") == {name: "exclude"}
    assert conditions(query, query, "topic") == {}


@pytest.mark.parametrize("role", ["also", "only"])
def test_a_name_beside_the_filter_in_force_yields_to_the_topic(role):
    held = {"mode": "any", "include": ["East Lab"], "exclude": []}
    query = "history of Moon Lab"
    assert conditions(query, query, role, publisher=held) == {}
    assert conditions("tides by Moon Lab", "tides", role, publisher=held) == {
        "Moon Lab": role
    }
