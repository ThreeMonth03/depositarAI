"""Check how the settings file names what is wrong, without its value."""

import json

import pytest

from depositarai.api.conversation.wire.agent_settings import (
    ExtensionSettings,
    SettingsError,
    checked_settings,
    read_settings,
)

MCP = {"mcp": "maps", "tool": "find", "purpose": "Find a place."}
AGENT = {
    "title": {"zh": "幫手", "en": "Helper"},
    "when": "Somebody needs help.",
    "prompt": "You help.",
    "tools": [],
}


def without(key):
    return {name: value for name, value in AGENT.items() if name != key}


@pytest.mark.parametrize(
    ("settings", "words"),
    [
        ([], "expected more keys below"),
        ({"agent": {}}, "agent: there is no such key"),
        ({"agents": {"a": without("title")}}, "agents.a.title: Field req"),
        ({"agents": {"a": without("when")}}, "agents.a.when: Field req"),
        ({"agents": {"a": without("prompt")}}, "agents.a.prompt: Field req"),
        ({"agents": {"a": without("tools")}}, "agents.a.tools: Field req"),
        (
            {"agents": {"a": {**AGENT, "title": {"en": "secret"}}}},
            "agents.a.title.zh: Field required",
        ),
        ({"agents": {"a": None}}, "agents.a: expected more keys below"),
        ({"agents": []}, "agents: expected more keys below"),
        ({"agents": {"My agent": AGENT}}, "agents.My agent: expected lower"),
        ({"agents": {"search": AGENT}}, "agents: the name search means"),
        (
            {"agents": {"a": {**AGENT, "model": "secret"}}},
            "agents.a.model: an agent can't have a model of its own yet",
        ),
        ({"agents": {"a": {**AGENT, "steps": 9}}}, "agents.a.steps: Input"),
        ({"tools": {"a": {}}}, "tools.a.class: Field required"),
        (
            {"tools": {"catalog_search": {"class": "a.B"}}},
            "tools: the site already has a tool catalog_search",
        ),
        (
            {"tools": {"a": {"class": "secret"}}},
            "tools.a.class: expected .* my_module.MyClass",
        ),
        ({"chooser": "secret"}, "chooser: Input should be 'model' or"),
        ({"tools": {"a": MCP}}, "tools: a: services has no maps"),
        ({"tools": {"a": {"mcp": "maps"}}}, "tools.a.tool: Field required"),
        (
            {"tools": {"a": {**MCP, "class": "my.Tool"}}},
            "tools.a.class: there is no such key",
        ),
        (
            {"tools": {"a": {**MCP, "tool": "a secret"}}},
            "tools.a.tool: expected the name that the server gives it",
        ),
        (
            {"tools": {"a": {**MCP, "input": {"day": {"type": "secret"}}}}},
            "tools.a.input.day.type: Input should be 'string'",
        ),
        (
            {
                "tools": {
                    "a": {
                        **MCP,
                        "input": {"day": {"type": "integer", "enum": ["1"]}},
                    }
                }
            },
            "tools.a.input.day: only a field of the type string has an enum",
        ),
    ],
)
def test_a_mistake_is_named_without_its_value(settings, words):
    with pytest.raises(SettingsError, match=words) as raised:
        checked_settings(settings)
    assert "secret" not in str(raised.value)
    assert "\n" not in str(raised.value)


def test_every_mistake_is_named():
    settings = {"agents": {"a": without("title"), "b": without("when")}}
    with pytest.raises(SettingsError) as raised:
        checked_settings(settings)
    first, second = raised.value.mistakes
    assert first.startswith("agents.a.title: ")
    assert second.startswith("agents.b.when: ")
    assert str(raised.value) == f"{first}; {second}"


def test_a_site_without_the_file_has_no_agents():
    assert read_settings(None) == read_settings("") == ExtensionSettings()


def test_the_site_reads_json(tmp_path):
    file = tmp_path / "extensions.json"
    with pytest.raises(SettingsError, match="as JSON: FileNotFoundError"):
        read_settings(str(file))
    file.write_text("agents: {}")
    with pytest.raises(SettingsError, match="as JSON: JSONDecodeError"):
        read_settings(str(file))
    file.write_text(json.dumps({"agents": {"helper": AGENT}}))
    assert read_settings(str(file)).agents["helper"].when == AGENT["when"]


def test_the_page_lists_agents_only_if_the_visitor_chooses():
    agents = {"helper": AGENT}
    assert checked_settings({"agents": agents}).offer() == {}
    assert checked_settings({"chooser": "visitor"}).offer() == {}
    visitor = checked_settings({"chooser": "visitor", "agents": agents})
    assert visitor.offer() == {
        "agents": [{"name": "helper", "title": AGENT["title"]}]
    }
