"""Let an agent use a tool of an MCP server, as the settings describe it."""

import json
import time
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, create_model

from depositarai.api.conversation.wire.agent_settings import (
    InputField,
    McpTool,
)
from depositarai.api.shared.mcp import Server
from depositarai.extension import Form, Table, Tool, ToolError

_TYPES = {"string": str, "integer": int, "number": float, "boolean": bool}


class RemoteTool(Tool):
    """:param settings: a tool with ``mcp`` in the settings file."""

    def __init__(self, settings: McpTool):
        self.settings = settings
        self.purpose = settings.purpose
        self.seconds = settings.seconds or Tool.seconds
        self.Input = _form(settings.input)

    def validate_input(self, given: dict[str, Any]):
        """Wrap one scalar only when the entire repaired form fits."""
        try:
            return self.Input.model_validate(given)
        except ValidationError:
            candidates = [
                name
                for name, field in self.settings.input.items()
                if field.many
                and type(given.get(name)) in (str, int, float, bool)
            ]
            if len(candidates) != 1:
                raise
            [name] = candidates
            try:
                return self.Input.model_validate(
                    {**given, name: [given[name]]}, strict=True
                )
            except ValidationError:
                pass
            raise

    def call_identity(self, given: dict[str, Any]):
        """Identify the call by what reaches the server, if the form fits."""
        try:
            request = self.validate_input(given)
        except ValidationError:
            return None
        # A null optional field and an omitted one send the same arguments.
        service = self.services[self.settings.mcp]
        return (
            service.address,
            service.key,
            self.settings.tool,
            self.arguments(request),
        )

    def arguments(self, request: Form):
        values = request.model_dump(by_alias=True)
        return {
            name: value
            for name, value in values.items()
            if value is not None or not self.settings.input[name].optional
        }

    def run(self, request: Form, *, deadline: float = float("inf")):
        service = self.services[self.settings.mcp]
        deadline = min(deadline, time.monotonic() + self.seconds)
        result = Server(service.address, service.key, deadline).ask(
            "tools/call",
            name=self.settings.tool,
            arguments=self.arguments(request),
        )
        return read_result(result)


def _form(fields: Mapping[str, InputField]):
    """Return a form that checks the input before the server gets it."""
    made: dict[str, Any] = {}
    for number, (name, given) in enumerate(fields.items()):
        kind: Any = _TYPES[given.type]
        if given.enum:
            kind = Literal[tuple(given.enum)]
        if given.many:
            kind = list[kind]
        if given.optional or given.nullable:
            kind = kind | None
        about = Field(
            default=None if given.optional else ...,
            alias=name,
            description=given.description or None,
        )
        # A server can use names that Python doesn't allow.
        made[f"field_{number}"] = (kind, about)
    return create_model("Input", __base__=Form, **made)


class _Resource(BaseModel):
    text: str | None = None


class _Part(BaseModel):
    text: str | None = None
    resource: _Resource = _Resource()
    # The address of a link.
    uri: str | None = None


class _Result(BaseModel):
    content: list[_Part] = Field(default_factory=list)
    structured: Any = Field(default=None, alias="structuredContent")
    failed: bool = Field(default=False, alias="isError")


def read_result(value: Mapping[str, Any]):
    """Return rows as a table for the page, and the rest for the model.

    The page shows no text, because servers write it for models.

    :raises ToolError: if the tool failed, in the words of the server.
    """
    result = _Result.model_validate(value)
    parts = [p.text or p.resource.text or p.uri for p in result.content]
    text = "\n".join(filter(None, parts))
    if result.failed:
        if not text.strip() and result.structured is not None:
            text = json.dumps(result.structured, ensure_ascii=False)
        raise ToolError(text)
    if result.structured is not None:
        return _table(result.structured) or result.structured
    unread = parts.count(None)
    if unread:
        note = f"{unread} images, sounds or files are left out"
        if not text:
            raise ToolError(note)
        return {"text": text, "note": note}
    return text or "done"


def _table(found: object):
    """Return rows with plain fields as a table, if the page can show it."""
    if isinstance(found, dict) and len(found) == 1:
        # Some servers can return only an object, so they wrap the rows.
        [found] = found.values()
    if not isinstance(found, list) or not found:
        return None
    if not all(isinstance(row, dict) for row in found):
        return None
    if any(isinstance(v, dict | list) for row in found for v in row.values()):
        return None
    columns = list(dict.fromkeys(name for row in found for name in row))
    try:
        # Too many columns would make the rows too large to build.
        Table(columns=columns, rows=[])
        rows = [[row.get(name) for name in columns] for row in found]
        return Table(columns=columns, rows=rows)
    except ValidationError:
        return None
