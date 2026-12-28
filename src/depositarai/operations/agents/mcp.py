"""Turn the list of tools of an MCP server into settings for the operator."""

import json
import re
import time
from collections.abc import Mapping, Sequence
from typing import Any, cast

import yaml
from pydantic import BaseModel, Field, ValidationError

from depositarai.api.conversation.agents.load import checked_tool, result_space
from depositarai.api.conversation.agents.remote_tool import RemoteTool
from depositarai.api.conversation.wire.agent_settings import (
    CATALOG_SEARCH,
    McpTool,
    SettingsError,
    faults,
)
from depositarai.api.shared.mcp import McpError, Server

_SECONDS = 30
# The list of a server with a hundred tools is long.
_MAX_BYTES = 4 * 1024 * 1024
_START = """\
# The model follows the texts below. Read them, change what isn't right, and
# delete each tool that your agents don't need.
"""
_HINTS = ("readOnlyHint", "destructiveHint")
# What the settings have a key for, or what says nothing to a model.
_KNOWN = {"type", "description", "enum", "const", "items", "title"}


class _Tool(BaseModel):
    name: str
    title: str | None = None
    description: str | None = None
    form: dict[str, Any] = Field(alias="inputSchema")
    annotations: dict[str, Any] = Field(default_factory=dict)


class _Page(BaseModel):
    tools: list[_Tool]
    nextCursor: str | None = None


class _UnusableError(ValueError):
    """Says what stands in the way."""


def ask_for_tools(address: str, key: str):
    """:raises SettingsError: if the server gives no list."""
    server = Server(address, key, time.monotonic() + _SECONDS, _MAX_BYTES)
    tools, more = [], {}
    seen = set()
    try:
        while more is not None:
            page = _Page.model_validate(server.ask("tools/list", **more))
            tools += page.tools
            if page.nextCursor in seen:
                raise SettingsError(f"{address}: it repeats a page cursor")
            seen.add(page.nextCursor)
            more = {"cursor": page.nextCursor} if page.nextCursor else None
    except TimeoutError:
        raise SettingsError(f"{address}: it took too long") from None
    except McpError as error:
        raise SettingsError(f"{address}: {error}") from None
    except ValidationError:
        raise SettingsError(f"{address}: its list isn't readable") from None
    return tools


def as_settings(name: str, service: Mapping[str, str], tools: Sequence[_Tool]):
    """Return the text for the settings file."""
    # Nobody should have to read a name that goes on in the next line.
    text = _START + _yaml({"services": {name: service}}, 1000) + "tools:\n"
    taken = {CATALOG_SEARCH}
    for tool in tools:
        try:
            entry, notes = _entry(name, tool)
        except (AttributeError, TypeError, ValueError) as error:
            clear = isinstance(error, (_UnusableError, SettingsError))
            why = error if clear else "its input isn't readable"
            text += _remark(f"Without {tool.name}, because {why}.")
            continue
        ours = first = _our_name(tool.name)
        number = 1
        while ours in taken:
            number += 1
            ours = f"{first[:27]}_{number}"
        taken.add(ours)
        text += "".join(map(_remark, notes))
        lines = _yaml({ours: entry}).splitlines()
        text += "".join(f"  {line}\n" for line in lines)
    return text


def _remark(text: str):
    # A line break of the server would end the remark.
    return f"  # {_short(text, 300)}\n"


def _yaml(value: Mapping[str, Any], width: int = 88):
    text = yaml.safe_dump(
        value,
        allow_unicode=True,
        default_flow_style=None,
        sort_keys=False,
        width=width,
    )
    return cast(str, text)


def _our_name(theirs: str):
    """Return a name that the settings accept: findPlace is find_place."""
    words = re.sub("([a-z0-9])([A-Z])", r"\1_\2", theirs).lower()
    words = re.sub("[^a-z0-9]+", "_", words).strip("_")
    return (words if words[:1].isalpha() else f"tool_{words}")[:31]


def _entry(service: str, tool: _Tool):
    """Return the settings of a tool, and what the operator should know."""
    form, fields, notes = tool.form, {}, _hints(tool.annotations)
    if form.keys() & {"$ref", "allOf", "anyOf", "oneOf"}:
        raise _UnusableError("its input isn't a plain list of fields")
    shared = {**form.get("definitions", {}), **form.get("$defs", {})}
    for name, field in form.get("properties", {}).items():
        optional = name not in form.get("required", [])
        try:
            fields[name] = _field(field, shared)
        except _UnusableError as error:
            if not optional:
                raise _UnusableError(f"its field {name} {error}") from None
            notes.append(f"The field {name} is missing here: it {error}.")
            continue
        if optional:
            # The site leaves the field out, so it never sends a null.
            fields[name].pop("nullable", None)
            fields[name]["optional"] = True
    missing = set(form.get("required", [])) - fields.keys()
    if missing:
        names = ", ".join(sorted(missing))
        raise _UnusableError(f"it needs {names} but doesn't describe it")
    about = _short(tool.description or tool.title or tool.name, 1000)
    entry: dict[str, Any] = {
        "mcp": service,
        "tool": tool.name,
        "purpose": about,
    }
    if fields:
        entry["input"] = fields
    try:
        settings = McpTool.model_validate(entry)
    except ValidationError as error:
        raise _UnusableError(faults(error)[0]) from None
    if not json.dumps(entry, ensure_ascii=False).isprintable():
        raise _UnusableError("it has a name with hidden characters")
    result_space("", {tool.name: checked_tool(RemoteTool(settings), None)})
    return entry, notes


def _hints(given: Mapping[str, Any]):
    if given.get("readOnlyHint") is True:
        return ["The server says that this tool only reads (readOnlyHint)."]
    said = [
        f"{key}: {json.dumps(given[key])}" for key in _HINTS if key in given
    ]
    return [
        "This tool may change something, so don't give it to a public site.",
        f"The server says {', '.join(said) or 'nothing about this'}.",
    ]


def _field(form: Mapping[str, Any], shared: Mapping[str, Any]):
    """Return one entry of ``input``."""
    form, nullable = _plain(form, shared)
    many = form.get("type") == "array"
    one = _plain(form.get("items", {}), shared)[0] if many else form
    values = [one["const"]] if "const" in one else one.get("enum", [])
    texts = [value for value in values if isinstance(value, str)]
    kind = one.get("type", "string" if texts else None)
    if kind not in {"string", "integer", "number", "boolean"}:
        raise _UnusableError("has parts of its own")
    if "x-mcp-header" in form:
        raise _UnusableError("also has to go into a header")
    # Only the server checks the rest, so the model has to read it.
    both = {**one, **form}
    about = [both.get("description")]
    about += [
        f"{key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in both.items()
        if key not in _KNOWN and value is not None
    ]
    if values and kind != "string":
        about.append(f"one of {values}")
    field = {"type": kind}
    if nullable:
        field["nullable"] = True
    if any(about):
        field["description"] = _short(", ".join(filter(None, about)), 500)
    if texts and kind == "string":
        field["enum"] = texts
    if many:
        field["list"] = True
    return field


def _plain(form: Mapping[str, Any], shared: Mapping[str, Any]):
    """Follow references and return the non-null form and its nullability."""
    nullable = False
    for _ in range(5):
        form = dict(form)
        if "$ref" in form:
            name = form.pop("$ref").rpartition("/")[2]
            form = {**shared.get(name, {}), **form}
            continue
        choices = form.pop("anyOf", None) or form.pop("oneOf", None)
        if isinstance(form.get("type"), list):
            choices = [{"type": kind} for kind in form.pop("type")]
        if not choices:
            break
        forms = [each for each in choices if each.get("type") != "null"]
        nullable |= len(forms) < len(choices)
        if len(forms) != 1:
            raise _UnusableError("can have several forms")
        form = {**forms[0], **form}
    return form, nullable


def _short(text: str, limit: int):
    """Return one line, without characters that nobody sees."""
    line = " ".join(text.split())
    line = "".join(sign for sign in line if sign.isprintable())
    return line if len(line) <= limit else f"{line[: limit - 1]}…"
