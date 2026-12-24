"""Load the classes that the settings file names."""

import os
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from django.utils.module_loading import import_string
from pydantic import BaseModel

from depositarai.api.conversation.wire.agent_settings import (
    CATALOG_SEARCH,
    MAX_TOOL_SECONDS,
    AgentSettings,
    ExtensionSettings,
    SettingsError,
    read_settings,
)
from depositarai.extension import Agent, Tool

from .catalog_search import CatalogSearch
from .foreign_code import ForeignCode

VARIABLE = "SEARCH_API_EXTENSIONS_FILE"


@dataclass(frozen=True)
class LoadedTool:
    code: Tool
    seconds: float
    # The JSON Schema of the input.
    form: dict[str, Any]
    threads: ForeignCode = field(default_factory=ForeignCode)


@dataclass(frozen=True)
class LoadedAgent:
    settings: AgentSettings
    code: Agent
    threads: ForeignCode = field(default_factory=ForeignCode)


def _tell_nobody(what: str, error: BaseException) -> None:
    """The reason can hold the words of a visitor, so the site drops it."""


@dataclass(frozen=True)
class Extensions:
    """What the operator has added. Without a settings file it is nothing."""

    chooser: str = "model"
    agents: dict[str, LoadedAgent] = field(default_factory=dict)
    tools: dict[str, LoadedTool] = field(default_factory=dict)
    # Gets what failed, and why. Only the command of the operator prints it.
    explain: Callable[[str, BaseException], None] = _tell_nobody


def extensions_from_environment() -> Extensions:
    """:raises SettingsError: naming what is wrong in the file."""
    return load(read_settings(os.environ.get(VARIABLE)))


def load(settings: ExtensionSettings) -> Extensions:
    """:raises SettingsError: naming each class that can't be used."""
    mistakes = []
    tools = {CATALOG_SEARCH: _checked(CatalogSearch(), None)}
    for name, tool in settings.tools.items():
        with _noted(f"tools.{name}", mistakes):
            tools[name] = _checked(_made(tool.path, Tool), tool.seconds)
    agents, known = {}, [CATALOG_SEARCH, *settings.tools]
    for name, agent in settings.agents.items():
        mistakes += [
            f"agents.{name}: tools: {tool} is none of these: "
            + ", ".join(known)
            for tool in agent.tools
            if tool not in known
        ]
        with _noted(f"agents.{name}", mistakes):
            code = _made(agent.path, Agent) if agent.path else Agent()
            agents[name] = LoadedAgent(agent, code)
    if mistakes:
        raise SettingsError(*mistakes)
    return Extensions(settings.chooser, agents, tools)


@contextmanager
def _noted(place, mistakes):
    """Go on after a mistake, so that one run finds all of them."""
    try:
        yield
    except SettingsError as error:
        mistakes.append(f"{place}: {error}")
    except Exception as error:  # noqa: BLE001
        # The code of an operator can raise anything.
        mistakes.append(f"{place}: {type(error).__name__}: {error}")


def _made(path, base):
    """Create an object of a class in the code of the operator."""
    found = import_string(path)
    if isinstance(found, type) and issubclass(found, base):
        return found()
    raise SettingsError(f"{path} is no subclass of {base.__name__}")


def _checked(code, seconds):
    """Find now what would otherwise fail before a visitor."""
    if not isinstance(code, CatalogSearch) and type(code).run is Tool.run:
        raise SettingsError("the class has no method run")
    if not code.purpose:
        raise SettingsError("the class has no purpose")
    seconds = seconds or code.seconds
    if not 0 < seconds <= MAX_TOOL_SECONDS:
        raise SettingsError(f"seconds: at most {MAX_TOOL_SECONDS}")
    try:
        return LoadedTool(code, seconds, input_form(code.Input))
    except RecursionError:
        raise SettingsError("the form Input contains itself") from None


def input_form(form: type[BaseModel]) -> dict[str, Any]:
    """Return the JSON Schema of a form, without references and defaults.

    A model service can wrap the schema, and a reference would then point to
    nothing. Some services refuse defaults.

    :raises RecursionError: for a form that contains itself.
    """
    schema = form.model_json_schema(mode="serialization")
    return _plain(schema, schema.pop("$defs", {}))


def _plain(node, definitions) -> Any:
    if isinstance(node, list):
        return [_plain(item, definitions) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        name = node["$ref"].removeprefix("#/$defs/")
        node = {**definitions[name], **node}
    plain = {
        key: _plain(item, definitions)
        for key, item in node.items()
        if key not in {"$ref", "default", "title"}
    }
    if "properties" in node:
        # A field can have the name title.
        plain["properties"] = {
            name: _plain(field, definitions)
            for name, field in node["properties"].items()
        }
    return plain
