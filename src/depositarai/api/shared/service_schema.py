"""Adapt JSON schemas for model services and check the original limits."""

import json
from collections.abc import Mapping
from functools import partial
from typing import Any

from depositarai.serialization import strict_json

from .json_schema import OUTSIDE_SCHEMA, OVER_LIMITS, text_matches

# The keywords of JSON Schema that no service in our guide refuses.
_KEYWORDS = ("type", "description", "enum")
# The description says these in words, and the check of the reply uses them.
_LIMITS = (
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "minimum",
    "maximum",
)
# A service gets a range with fewer values as a list of them.
_LONG_RANGE = 100


def done_reason(text: str, schema: Mapping[str, Any]):
    """Return ``stop`` for a good reply, or what is wrong with it."""
    form = _portable(schema, schema.get("$defs", {}), limits=False)
    if not text_matches(text, form):
        return OUTSIDE_SCHEMA
    return "stop" if text_matches(text, schema) else OVER_LIMITS


def service_form(schema: Mapping[str, Any]):
    """Write a schema without what a service in our guide refuses.

    The strict form of OpenAI wants an object as the root, closed objects and
    each field of an object.
    """
    shared = schema.get("$defs", {})
    if "anyOf" in schema:
        schema = {"type": "object", "properties": {"reply": schema}}
    return _portable(schema, shared)


def _portable(
    node: Mapping[str, Any], shared: Mapping[str, Any], *, limits: bool = True
):
    """Leave out what a service may refuse, and put each reference in place.

    :param limits: whether to say the limits in a way that each service takes.
    """
    inner = partial(_portable, shared=shared, limits=limits)
    if "$ref" in node:
        node = {**shared[node["$ref"].removeprefix("#/$defs/")], **node}
    form = {word: node[word] for word in _KEYWORDS if word in node}
    if options := node.get("anyOf") or node.get("oneOf"):
        # Anthropic refuses a type or fields beside a union.
        form = {word: form[word] for word in form.keys() & {"description"}}
        return form | {"anyOf": [inner(option) for option in options]}
    if "const" in node:
        form["enum"] = [node["const"]]
    if limits:
        form |= _said_limits(node)
    if "items" in node:
        form["items"] = inner(node["items"])
    if node.get("type") == "object":
        fields = node.get("properties", {})
        form["properties"] = {
            name: inner(field) for name, field in fields.items()
        }
        form |= {"required": [*fields], "additionalProperties": False}
    return form


def _said_limits(node: Mapping[str, Any]):
    """List the values of a short range, and say any other limit in words."""
    low, high = node.get("minimum"), node.get("maximum")
    if (
        node.get("type") == "integer"
        and isinstance(low, int)
        and isinstance(high, int)
        and 0 <= high - low < _LONG_RANGE
    ):
        return {"enum": [*range(low, high + 1)]}
    limits = [f"{word} {node[word]}" for word in _LIMITS if word in node]
    if not limits:
        return {}
    text = f"{node.get('description', '')}\nLimits: {', '.join(limits)}"
    return {"description": text.strip()}


def unpack_reply(text: str, required: bool):
    """Keep the planner's retry for bad replies during a search."""
    try:
        value = strict_json(text.encode())
    except (ValueError, RecursionError):
        if required:
            raise
        return text
    if type(value) is dict and set(value) == {"reply"}:
        return json.dumps(value["reply"], ensure_ascii=False)
    if required:
        raise ValueError("missing reply wrapper")
    return text
