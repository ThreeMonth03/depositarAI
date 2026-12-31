"""Load the classes that the settings file names."""

import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, RootModel

from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.flow import (
    MessagePiece,
    PlacedPiece,
    SummaryPiece,
    prepare,
)
from depositarai.api.conversation.overview.reply import SummaryReply
from depositarai.api.conversation.wire.agent_settings import (
    CATALOG_SEARCH,
    MAX_TOOL_SECONDS,
    AgentSettings,
    ExtensionSettings,
    McpTool,
    SettingsError,
    read_settings,
)
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.shared.model_service import read_key
from depositarai.api.shared.service_schema import lost_field
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.extension import Agent, Service, Step, Tool
from depositarai.ollama import OPTIONS

from .ask import step_prompt
from .catalog_search import CatalogSearch
from .classes import check_call, collect_mistakes, create
from .foreign_code import ForeignCode
from .remote_tool import RemoteTool
from .yaml_settings import read_yaml

if TYPE_CHECKING:
    from depositarai.api.conversation.overview.ask import Summary

DEFAULT = Path(__file__).parents[3] / "flow.yaml"
VARIABLE = "SEARCH_API_EXTENSIONS_FILE"
# The model reads them for each step, beside the prompt and the results.
MAX_OFFER_CHARS = 16_000
MAX_RESULTS_CHARS = 8000
CONTEXT = OPTIONS["num_ctx"] - OPTIONS["num_predict"]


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
    results_chars: int
    threads: ForeignCode = field(default_factory=ForeignCode)


def _tell_nobody(what: str, error: BaseException) -> None:
    """The reason can hold the words of a visitor, so the site drops it."""


@dataclass(frozen=True)
class FlowOverride:
    """Where one list of the site differs from the installed flow."""

    missing: tuple[str, ...] = ()
    own: frozenset[str] = frozenset()
    changed: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Extensions:
    """The agents, tools and steps of one site."""

    chooser: str
    agents: dict[str, LoadedAgent]
    tools: dict[str, LoadedTool]
    steps: dict[str, PlacedPiece[TurnContext]]
    summary: dict[str, PlacedPiece["Summary"]]
    flow_overrides: dict[str, FlowOverride]
    # Gets what failed, and why. Only the command of the operator prints it.
    explain: Callable[[str, BaseException], None] = _tell_nobody

    literal: dict[str, PlacedPiece[TurnContext]] = field(default_factory=dict)

    def missing_rows(self):
        for name, override in self.flow_overrides.items():
            if override.missing:
                yield f"Missing from {name}: {', '.join(override.missing)}"


def extensions_from_environment(*, literal: bool = False) -> Extensions:
    """:raises SettingsError: naming what is wrong in the file."""
    path = os.environ.get(VARIABLE)
    folder = Path(path).parent if path else None
    return load(
        read_settings(None if literal else path), folder, literal=literal
    )


def load(
    settings: ExtensionSettings,
    folder: Path | None = None,
    *,
    literal: bool = False,
) -> Extensions:
    """:param folder: has the Python files of the operator, if any.

    :raises SettingsError: naming each class that can't be used.
    """
    _add_folder(folder)
    if literal:
        lists, overrides = _load_flow(folder, literal=True)
        return Extensions("", {}, {}, lists["literal"], {}, overrides)
    services, mistakes = {}, []
    for name, service in settings.services.items():
        with collect_mistakes(f"services.{name}", mistakes):
            key = read_key(f"{name}_service_key")
            services[name] = Service(address=service.address, key=key)
    tools = {CATALOG_SEARCH: checked_tool(CatalogSearch(), None)}
    for name, tool in settings.tools.items():
        with collect_mistakes(f"tools.{name}", mistakes):
            if isinstance(tool, McpTool):
                code = RemoteTool(tool)
            else:
                code = create(tool.path, Tool)
                check_call(tool.path, code.run, "run", "request")
            code.services = {
                each: services[each]
                for each in tool.services
                if each in services
            }
            tools[name] = checked_tool(code, tool.seconds)
    agents, known = {}, [CATALOG_SEARCH, *settings.tools]
    for name, agent in settings.agents.items():
        mistakes += [
            f"agents.{name}: tools: {tool} is none of these: "
            + ", ".join(known)
            for tool in agent.tools
            if tool not in known
        ]
        with collect_mistakes(f"agents.{name}", mistakes):
            handler = create(agent.path, Agent) if agent.path else Agent()
            if agent.path:
                check_call(agent.path, handler.answer, "answer", "turn")
                check_call(
                    agent.path, handler.after_tools, "after_tools", "turn"
                )
            allowed = {key: tools[key] for key in agent.tools if key in tools}
            room = result_space(agent.prompt, allowed)
            agents[name] = LoadedAgent(agent, handler, room)
    lists, overrides = {}, {}
    try:
        lists, overrides = _load_flow(folder)
    except SettingsError as error:
        mistakes.extend(error.mistakes)
    if mistakes:
        raise SettingsError(*mistakes)
    return Extensions(
        settings.chooser,
        agents,
        tools,
        lists["message"],
        lists["summary"],
        overrides,
        literal=lists["literal"],
    )


def _add_folder(folder: Path | None):
    if folder:
        # At the end, so that no file there can replace a module of Python.
        sys.path.append(str(folder.resolve()))  # noqa: TID251


def _flow_path(folder: Path | None):
    if folder is None:
        return DEFAULT
    if (folder / "flow.yml").exists():
        raise SettingsError("flow.yml: use flow.yaml")
    candidate = folder / "flow.yaml"
    if candidate.exists() or candidate.is_symlink():
        return candidate
    return DEFAULT


def _load_flow(folder: Path | None, *, literal: bool = False):
    path = _flow_path(folder)
    ours = read_yaml(DEFAULT, None)
    plan = ours if path == DEFAULT else read_yaml(path, None)
    if not isinstance(plan, dict) or not plan or plan.keys() - ours.keys():
        raise SettingsError(
            f"{path.name}: use the lists message, literal or summary"
        )
    # A site only writes down the list that it changes.
    overrides = plan.keys() if path != DEFAULT else ()
    plan = ours | plan
    lists = ("literal",) if literal else ("message", "literal", "summary")
    effective = {
        key: _prepare(path if key in overrides else DEFAULT, key, plan[key])
        for key in lists
    }
    differences = {
        name: _compare_rows(ours[name], plan[name])
        for name in overrides
        if name in effective
    }
    return effective, differences


def _compare_rows(built_in: list[dict], site: list[dict]) -> FlowOverride:
    """Compare the validated lists by ID, leaving out the entry row."""
    original = {row["id"]: row for row in built_in if "id" in row}
    current = {row["id"]: row for row in site if "id" in row}
    missing = tuple(name for name in original if name not in current)
    own = set(current.keys() - original.keys())
    changed = {}
    for name, row in current.items():
        if name not in original:
            continue
        fields = tuple(
            key for key in ("class", "next") if row[key] != original[name][key]
        )
        if fields:
            changed[name] = fields
        if "class" in fields:
            own.add(name)
    return FlowOverride(missing, frozenset(own), changed)


@cache
def default_summary():
    """Use the installed steps for standalone worker calls."""
    return _load_flow(None)[0]["summary"]


def _prepare(path: Path, name: str, rows: Any):
    try:
        if name == "summary":
            return prepare(rows, SummaryPiece, SummaryReply, OverviewRequest)
        return prepare(rows, MessagePiece)
    except SettingsError as error:
        raise SettingsError(
            *(f"{path.name}: {name}: {mistake}" for mistake in error.mistakes)
        ) from None


def checked_tool(code: Tool, seconds: float | None):
    """Find now what would otherwise fail before a visitor."""
    if not isinstance(code, CatalogSearch) and type(code).run is Tool.run:
        raise SettingsError("the class has no method run")
    if not isinstance(code.purpose, str) or not code.purpose.strip():
        raise SettingsError("the class has no purpose. Write it as a text")
    seconds = seconds or code.seconds
    if not 0 < seconds <= MAX_TOOL_SECONDS:
        raise SettingsError(f"seconds: at most {MAX_TOOL_SECONDS}")
    if issubclass(code.Input, RootModel):
        raise SettingsError("Input is a RootModel. Write a class Input(Form)")
    try:
        form = input_form(code.Input)
    except RecursionError:
        raise SettingsError("the form Input contains itself") from None
    if name := lost_field(form):
        raise SettingsError(
            f"Input: {name}: a class without fields can't be one of several "
            "choices, or the entry that a list needs. Give the class a field"
        )
    return LoadedTool(code, seconds, form)


def _tokens(text: str):
    ascii_chars = sum(char.isascii() for char in text)
    return len(text) - ascii_chars + (ascii_chars + 2) // 3


def include_inputs(request: dict[str, Any], steps: list[Step]):
    """Repeat the input of each use, the first ones first, while it fits."""
    payload = request["payload"]
    room = CONTEXT - _tokens(request["prompt"]) - 1
    for item, step in zip(payload["steps"], steps, strict=True):
        item["input"] = step.input
        if _tokens(json.dumps(payload, ensure_ascii=False)) > room:
            item["input"] = None


def result_space(prompt: str, tools: Mapping[str, LoadedTool]):
    """Return the characters left for results in a step request."""
    # Ollama's context and answer limits, three queries (message, subject,
    # previous), and 512 tokens for the chat template, clock and step data.
    with_tools = step_prompt(prompt, tools)
    without_tools = step_prompt(prompt, {})
    fixed = _tokens(with_tools)
    room = CONTEXT - 3 * MAX_QUERY_CHARS - 512 - fixed
    if room < 2000:
        instructions = _tokens(without_tools)
        raise SettingsError(
            f"instructions and rules take about {instructions} tokens and "
            f"tools {fixed - instructions}, leaving fewer than 2000 "
            "characters for results. Use fewer tools or shorter texts"
        )
    size = len(with_tools) - len(without_tools)
    if size > MAX_OFFER_CHARS:
        raise SettingsError(
            f"tools: their purposes and fields have {size} characters, and "
            f"the model can read {MAX_OFFER_CHARS}. Give the agent fewer tools"
        )
    return min(room, MAX_RESULTS_CHARS)


def input_form(form: type[BaseModel]) -> dict[str, Any]:
    """Return the JSON Schema of a form, without references and defaults.

    A model service can wrap the schema, and a reference would then point to
    nothing. Some services refuse defaults.

    :raises RecursionError: for a form that contains itself.
    """
    schema = form.model_json_schema(mode="serialization")
    return _plain(schema, schema.pop("$defs", {}))


def _plain(node: Any, definitions: Mapping[str, Any]) -> Any:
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
        if key not in {"$ref", "default", "title", "properties"}
    }
    if "properties" in node:
        # Field names can also be schema keywords such as title or $ref.
        plain["properties"] = {
            name: _plain(field, definitions)
            for name, field in node["properties"].items()
        }
    return plain
