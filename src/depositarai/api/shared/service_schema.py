"""Adapt JSON schemas for model services and check the original limits."""

import json
from collections.abc import Mapping
from functools import partial
from typing import Any

from depositarai.serialization import strict_json

from .json_schema import (
    OUTSIDE_SCHEMA,
    OVER_LIMITS,
    matches_schema,
    text_matches,
)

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
    form = _portable(schema, schema.get("$defs", {}), sent=False)
    if not text_matches(text, form):
        return OUTSIDE_SCHEMA
    return "stop" if text_matches(text, schema) else OVER_LIMITS


def service_form(schema: Mapping[str, Any]):
    """Write a schema without what a service in our guide refuses.

    The strict form of OpenAI wants an object as the root, closed objects and
    each field of an object. Groq refuses an object without fields, so the
    form leaves it out, and :func:`with_empty_fields` puts it back.
    """
    shared = schema.get("$defs", {})
    if "anyOf" in schema:
        schema = {"type": "object", "properties": {"reply": schema}}
    return _portable(schema, shared)


def _portable(
    node: Mapping[str, Any], shared: Mapping[str, Any], *, sent: bool = True
):
    """Leave out what a service may refuse, and put each reference in place.

    :param sent: whether a service gets the form. It then says the limits in
        a way that each service takes, and asks for nothing that is empty.
        Otherwise it only checks a whole reply.
    """
    inner = partial(_portable, shared=shared, sent=sent)
    node = _resolved(node, shared)
    form = {word: node[word] for word in _KEYWORDS if word in node}
    if options := node.get("anyOf") or node.get("oneOf"):
        # Anthropic refuses a type or fields beside a union.
        form = {word: form[word] for word in form.keys() & {"description"}}
        choices = [inner(option) for option in options]
        if sent:
            choices = [choice for choice in choices if not _is_empty(choice)]
        return form | {"anyOf": choices}
    if "const" in node:
        form["enum"] = [node["const"]]
    if sent:
        form |= _said_limits(node)
    if "items" in node:
        form["items"] = inner(node["items"])
    if node.get("type") == "object":
        fields = {
            name: inner(field)
            for name, field in node.get("properties", {}).items()
        }
        if sent:
            fields = {k: v for k, v in fields.items() if not _is_empty(v)}
        form |= {
            "properties": fields,
            "required": [*fields],
            "additionalProperties": False,
        }
    return form


def _resolved(node: Mapping[str, Any], shared: Mapping[str, Any]):
    if "$ref" not in node:
        return node
    return {**shared[node["$ref"].removeprefix("#/$defs/")], **node}


def _is_empty(form: Mapping[str, Any]):
    """Whether a form only has objects without fields."""
    if "anyOf" in form:
        return all(_is_empty(choice) for choice in form["anyOf"])
    if "items" in form:
        return _is_empty(form["items"])
    fields = form.get("properties")
    return fields is not None and all(map(_is_empty, fields.values()))


def lost_field(form: Mapping[str, Any], name: str = "") -> str:
    """Name a field with a choice or a list that a service can't express.

    Without its empty objects, a choice loses an option, and a list that needs
    an entry has none.
    """
    options = form.get("anyOf") or form.get("oneOf") or ()
    empty = {_is_empty(option) for option in options}
    if len(empty) > 1 or (form.get("minItems") and _is_empty(form)):
        return name
    items = [form["items"]] if "items" in form else []
    inside = [
        *form.get("properties", {}).items(),
        *((name, part) for part in (*options, *items)),
    ]
    return next(filter(None, (lost_field(f, n) for n, f in inside)), "")


def with_empty_fields(text: str, schema: Mapping[str, Any]):
    """Put back what :func:`service_form` left out, so nobody misses it."""
    try:
        value = strict_json(text.encode())
        whole = _filled(value, schema, schema.get("$defs", {}))
    except (ValueError, RecursionError, LookupError, TypeError):
        return text
    if whole == value:
        return text
    # Without spaces, the client rarely cuts what fitted before.
    return json.dumps(whole, ensure_ascii=False, separators=(",", ":"))


def _filled(value: Any, node: Mapping[str, Any], shared: Mapping[str, Any]):
    node = _resolved(node, shared)
    for option in node.get("anyOf") or node.get("oneOf") or ():
        whole = _filled(value, option, shared)
        if matches_schema(whole, _portable(option, shared, sent=False)):
            return whole
    if type(value) is list:
        items = node.get("items", {})
        return [_filled(item, items, shared) for item in value]
    if type(value) is not dict:
        return value
    fields = node.get("properties", {})
    left_out = {
        name: _filled(_nothing(field, shared), field, shared)
        for name, field in fields.items()
        if name not in value and _is_empty(_portable(field, shared))
    }
    return left_out | {
        name: _filled(item, fields.get(name, {}), shared)
        for name, item in value.items()
    }


def _nothing(node: Mapping[str, Any], shared: Mapping[str, Any]) -> Any:
    node = _resolved(node, shared)
    if choices := node.get("anyOf") or node.get("oneOf"):
        return _nothing(choices[0], shared)
    return [] if node.get("type") == "array" else {}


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
