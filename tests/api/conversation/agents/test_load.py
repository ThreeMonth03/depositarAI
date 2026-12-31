"""Check how the classes of an operator are loaded, and what is refused."""

import asyncio
import importlib
import json
import sys
from datetime import date
from types import SimpleNamespace

import pytest
from pydantic import Field

from depositarai.api.conversation.agents import load
from depositarai.api.conversation.agents.use_tool import use_tool
from depositarai.api.conversation.wire.agent_settings import (
    SettingsError,
    checked_settings,
)
from depositarai.api.shared import model_service
from depositarai.extension import Agent, Form, Service, Tool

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


class Gauge(Tool):
    purpose = "Read the gauge."

    class Reading(Form):
        kind: str
        value: int

    def run(self, request):
        return self.Reading(kind="rain", value=3)


def test_a_tool_keeps_the_kind_of_its_reading():
    extensions = loaded(tools={"gauge": {"class": f"{HERE}.Gauge"}})
    turn = SimpleNamespace(request_id="r-1", timing={})
    step, _ = asyncio.run(use_tool(turn, extensions, "gauge", {}, 500))
    assert step.result == {"kind": "rain", "value": 3}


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


class NoField(Form):
    pass


class Choice(Shout):
    class Input(Form):
        options: NoField | None


class Entries(Shout):
    class Input(Form):
        parts: list[NoField] = Field(min_length=1)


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


@pytest.mark.parametrize(
    ("base", "method", "definition"),
    [
        ("Tool", "run", "async def run(self, request): pass"),
        ("Tool", "run", "def run(self, request): yield request"),
        ("Tool", "run", "async def run(self, request): yield request"),
        ("Agent", "answer", "async def answer(self, turn): pass"),
        ("Tool", "run", "def run(self, *, request): pass"),
        ("Agent", "answer", "def answer(self): pass"),
        ("Agent", "after_tools", "def after_tools(self): pass"),
        ("Agent", "after_tools", "def after_tools(self, turn, hidden): pass"),
        ("Agent", "after_tools", "async def after_tools(self, turn): pass"),
        ("Tool", "run", "run = None"),
        ("Agent", "answer", "answer = None"),
    ],
)
def test_a_bad_call_stops_the_api_before_a_turn(
    tmp_path, monkeypatch, base, method, definition
):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv(load.VARIABLE, str(tmp_path / "extensions.json"))
    (tmp_path / "bad_calls.py").write_text(
        "from depositarai.extension import Agent, Tool\n"
        f"class Broken({base}):\n"
        "    purpose = 'Work.'\n"
        f"    {definition}\n"
    )
    settings = {"tools": {"shout": {"class": "bad_calls.Broken"}}}
    if base == "Agent":
        agent = {**AGENT, "tools": [], "class": "bad_calls.Broken"}
        settings = {"agents": {"helper": agent}}
    (tmp_path / "extensions.json").write_text(json.dumps(settings))
    try:
        with pytest.raises(SettingsError, match=method) as caught:
            load.extensions_from_environment()
        assert "bad_calls" not in str(caught.value)
        assert "Broken" not in str(caught.value)
        assert "hidden" not in str(caught.value)
    finally:
        sys.modules.pop("bad_calls", None)


def test_the_call_can_take_an_optional_argument_or_a_different_name():
    class Optional(Shout):
        def run(self, value, /, locale="en"):
            return locale

    class Named(Agent):
        def answer(self, message, *, locale=None):
            return message.reply

    module = sys.modules[HERE]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module, "Optional", Optional, raising=False)
        patch.setattr(module, "Named", Named, raising=False)
        loaded(
            tools={"shout": {"class": f"{HERE}.Optional"}},
            agents={"helper": {**AGENT, "class": f"{HERE}.Named"}},
        )


def test_a_tool_gets_only_its_own_services(monkeypatch, tmp_path):
    monkeypatch.setattr(model_service, "KEYS", tmp_path)
    key = tmp_path / "bank_service_key"
    key.write_text("word-1\n")
    key.chmod(0o600)
    bank = {"address": "https://bank.example", "provider": "Bank"}
    services = {
        "bank": {**bank, "keySecret": "bank-key"},
        "post": {"address": "http://10.0.0.27", "provider": "own"},
    }
    tools = {
        "pay": {"class": f"{HERE}.Shout", "services": ["bank"]},
        "send": {"class": f"{HERE}.Shout", "services": ["post"]},
        "shout": {"class": f"{HERE}.Shout"},
    }
    found = loaded(services=services, tools=tools).tools
    service = Service(address="https://bank.example", key="word-1")
    assert found["pay"].code.services == {"bank": service}
    assert "word-1" not in repr(service)
    assert set(found["send"].code.services) == {"post"}
    assert found["shout"].code.services == {}
    key.write_text("two words")
    with pytest.raises(
        SettingsError, match="^services.bank: bank_service_key"
    ):
        loaded(services=services, tools=tools)


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"address": "models.example"}, "services.a.address: expected an add"),
        ({"address": "https://192.0.2.256"}, "services.a.address: expected"),
        ({"address": "https://a.example:65536"}, "services.a.address: exp"),
        ({"address": "https://a.example:0"}, "services.a.address: expected"),
        ({"address": "http://models.example"}, "services.a: http:// works on"),
        ({"provider": "own"}, "services.a: provider: own works only with"),
        ({"provider": ""}, "services.a.provider: expected 1 to 120"),
        ({"keySecret": "My key"}, "services.a.keySecret: expected the name"),
    ],
)
def test_a_service_that_can_not_work_is_refused(change, words):
    service = {"address": "https://models.example", "provider": "Example"}
    with pytest.raises(SettingsError) as raised:
        loaded(services={"a": {**service, **change}})
    [mistake] = raised.value.mistakes
    assert mistake.startswith(words)


def test_a_service_without_a_tool_opens_no_network():
    service = {"address": "https://models.example", "provider": "Example"}
    with pytest.raises(SettingsError) as raised:
        loaded(services={"a": service})
    assert raised.value.mistakes == (
        "services.a: no tool uses it, and a search step can't",
    )


def test_a_tool_can_not_use_an_unknown_service():
    tools = {"pay": {"class": f"{HERE}.Shout", "services": ["bank", "post"]}}
    words = "tools: pay: services has no bank; pay: services has no post"
    with pytest.raises(SettingsError, match=words):
        loaded(tools=tools)


def test_a_file_of_the_operator_replaces_no_module_of_python(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(sys, "path", [*sys.path])
    monkeypatch.delitem(sys.modules, "colorsys", raising=False)
    (tmp_path / "colorsys.py").write_text("raise SystemExit")
    load.load(checked_settings({}), tmp_path)
    assert hasattr(importlib.import_module("colorsys"), "rgb_to_hls")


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
        (
            "no_such_module.Tool",
            "tools.a: missing module no_such_module",
        ),
        (f"{HERE}.Missing", "tools.a: test_load.py has no class Missing"),
        (f"{HERE}.Careful", "tools.a: .*Careful is no subclass of Tool"),
        (f"{HERE}.Broken", r"tools.a: .*constructor failed \(OSError\)"),
        (f"{HERE}.WithoutRun", "tools.a: the class has no method run"),
        (f"{HERE}.WithoutPurpose", "tools.a: the class has no purpose"),
        (f"{HERE}.Slow", "tools.a: seconds: at most 30"),
        (f"{HERE}.Endless", "tools.a: the form Input contains itself"),
        (f"{HERE}.Choice", "tools.a: Input: options: a class without fields"),
        (f"{HERE}.Entries", "tools.a: Input: parts: a class without fields"),
    ],
)
def test_a_class_that_can_not_work_is_refused(name, words):
    with pytest.raises(SettingsError, match=words) as error:
        loaded(tools={"a": {"class": name}})
    assert "there is no such table" not in str(error.value)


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


def test_an_agent_with_too_little_room_for_results_is_refused(monkeypatch):
    monkeypatch.setattr(Shout, "purpose", "查" * 3000)
    tools = {"shout": {"class": f"{HERE}.Shout"}}
    agent = {**AGENT, "prompt": "說" * 8000}
    words = r"agents.a: .*about 8\d{3} tokens and tools 3\d{3},"
    with pytest.raises(SettingsError, match=words) as error:
        loaded(agents={"a": agent}, tools=tools)
    assert "Use fewer tools or shorter texts" in str(error.value)


def test_the_tools_still_have_a_character_limit():
    class Long(Shout):
        purpose = "Shout. " * 1500

    tool = load.checked_tool(Long(), 1)
    with pytest.raises(SettingsError, match="Give the agent fewer tools"):
        load.result_space("", {"a": tool, "b": tool})
    assert load.result_space("", {"a": tool}) == load.MAX_RESULTS_CHARS
