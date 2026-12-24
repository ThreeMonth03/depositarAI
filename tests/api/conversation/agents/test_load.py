"""Check how the classes of an operator are loaded, and what is refused."""

import json
from datetime import date

import pytest

from depositarai.api.conversation.agents import load
from depositarai.api.conversation.wire.agent_settings import (
    SettingsError,
    checked_settings,
)
from depositarai.extension import Agent, Form, Tool

HERE = __name__
AGENT = {
    "title": {"zh": "幫手", "en": "Helper"},
    "when": "Somebody needs help.",
    "prompt": "You help.",
    "tools": ["shout"],
}


class Shout(Tool):
    purpose = "Shout."

    class Input(Form):
        class Place(Form):
            title: str

        word: str = "a"
        day: date | None = None
        places: list[Place]

    def run(self, _request):
        return "!"


class WithoutPurpose(Tool):
    def run(self, _request):
        return "!"


class WithoutRun(Tool):
    purpose = "Do nothing."


class Slow(Shout):
    seconds = 31


class Broken(Shout):
    def __init__(self):
        raise OSError("there is no such table")


class Endless(Shout):
    class Input(Form):
        child: "Endless.Input | None"


class Careful(Agent):
    pass


def loaded(**settings):
    return load.load(checked_settings(settings))


def test_a_file_adds_agents_and_tools(monkeypatch, tmp_path):
    file = tmp_path / "extensions.json"
    settings = {
        "agents": {
            "helper": AGENT,
            "careful": {**AGENT, "class": f"{HERE}.Careful"},
        },
        "tools": {"shout": {"class": f"{HERE}.Shout", "seconds": 3}},
    }
    file.write_text(json.dumps(settings))
    monkeypatch.setenv(load.VARIABLE, str(file))
    found = load.extensions_from_environment()
    assert type(found.agents["helper"].code) is Agent
    assert type(found.agents["careful"].code) is Careful
    assert set(found.tools) == {"catalog_search", "shout"}
    assert found.tools["shout"].seconds == 3


def test_without_a_file_nothing_is_added(monkeypatch):
    monkeypatch.delenv(load.VARIABLE, raising=False)
    assert load.extensions_from_environment().agents == {}


def test_the_form_has_all_fields_and_no_reference():
    place = {
        "type": "object",
        "properties": {"title": {"type": "string"}},
        "required": ["title"],
        "additionalProperties": False,
    }
    form = load.input_form(Shout.Input)
    assert form == {
        "type": "object",
        "properties": {
            "word": {"type": "string"},
            "day": {
                "anyOf": [
                    {"type": "string", "format": "date"},
                    {"type": "null"},
                ]
            },
            "places": {"type": "array", "items": place},
        },
        "required": ["word", "day", "places"],
        "additionalProperties": False,
    }


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("no_such_module.Tool", "tools.a: ModuleNotFoundError: No mod"),
        (f"{HERE}.Missing", "tools.a: ImportError: .*Missing"),
        (f"{HERE}.Careful", "tools.a: .*Careful is no subclass of Tool"),
        (f"{HERE}.Broken", "tools.a: OSError: there is no such table"),
        (f"{HERE}.WithoutRun", "tools.a: the class has no method run"),
        (f"{HERE}.WithoutPurpose", "tools.a: the class has no purpose"),
        (f"{HERE}.Slow", "tools.a: seconds: at most 30"),
        (f"{HERE}.Endless", "tools.a: the form Input contains itself"),
    ],
)
def test_a_class_that_can_not_work_is_refused(name, words):
    with pytest.raises(SettingsError, match=words):
        loaded(tools={"a": {"class": name}})


def test_every_class_that_can_not_work_is_named():
    agent = {**AGENT, "class": f"{HERE}.Shout"}
    tools = {
        "shout": {"class": f"{HERE}.WithoutRun"},
        "slow": {"class": f"{HERE}.Slow"},
    }
    with pytest.raises(SettingsError) as raised:
        loaded(agents={"a": agent}, tools=tools)
    # The agent uses a tool that is wrong itself, but not unknown.
    assert [each.split(": ")[0] for each in raised.value.mistakes] == [
        "tools.shout",
        "tools.slow",
        "agents.a",
    ]


def test_an_unknown_tool_is_refused_with_the_known_ones():
    words = "agents.a: tools: shout is none of these: catalog_search, loud"
    with pytest.raises(SettingsError, match=words):
        loaded(agents={"a": AGENT}, tools={"loud": {"class": f"{HERE}.Shout"}})
