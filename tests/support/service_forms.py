"""Play a model service that takes only what every service takes.

Azure OpenAI and Anthropic refuse the lengths, counts and ranges of a JSON
schema. Groq refuses an object without fields. The newest models of Anthropic
also refuse a temperature below 1.
"""

import json
from collections.abc import Mapping
from typing import Any

from tests.api.shared.test_model_service import completion, refusal

KEYWORDS = {
    "type",
    "description",
    "enum",
    "anyOf",
    "items",
    "properties",
    "required",
    "additionalProperties",
}
INNER = {"items", "properties"}
# The first two limits are those of Azure OpenAI, and the last is OpenAI's.
MAX_LEVELS = 5
MAX_FIELDS = 100
MAX_VALUES = 1000


def faults(form: Mapping[str, Any]) -> list[str]:
    """Name what a service refuses in the form of a reply."""
    parts = [*_parts(form, 1)]
    objects = [part for part, _ in parts if part.get("type") == "object"]
    levels, fields, values = size(form)
    checks = {
        "root": form in objects,
        "anyOf beside others": all(
            part.keys() <= {"anyOf", "description"}
            for part, _ in parts
            if "anyOf" in part
        ),
        "open object": all(
            part["additionalProperties"] is False for part in objects
        ),
        "object without fields": all(part["properties"] for part in objects),
        "optional field": all(
            part["required"] == [*part["properties"]] for part in objects
        ),
        "levels": levels <= MAX_LEVELS,
        "fields": fields <= MAX_FIELDS,
        "values": values <= MAX_VALUES,
    }
    words = {word for part, _ in parts for word in part.keys() - KEYWORDS}
    return sorted(words) + [name for name, kept in checks.items() if not kept]


def size(form: Mapping[str, Any]):
    """Count the levels, the fields and the values to choose from.

    A list counts as a level too, to be on the safe side.
    """
    parts = [*_parts(form, 1)]
    return (
        max(level for part, level in parts if part.keys() & INNER),
        sum(len(part.get("properties", ())) for part, _ in parts),
        sum(len(part.get("enum", ())) for part, _ in parts),
    )


def _parts(part: Mapping[str, Any], level: int):
    yield part, level
    for option in part.get("anyOf", ()):
        yield from _parts(option, level)
    for field in part.get("properties", {}).values():
        yield from _parts(field, level + 1)
    if "items" in part:
        yield from _parts(part["items"], level + 1)


def fitting(schema: Mapping[str, Any], shared: Mapping[str, Any] = {}) -> Any:
    """Write a reply that keeps to a schema, with the last of each choice."""
    schema, shared = _followed(schema, shared)
    if "anyOf" in schema:
        return fitting(schema["anyOf"][-1], shared)
    if "enum" in schema:
        return schema["enum"][-1]
    if schema["type"] == "object":
        fields = schema.get("properties", {}).items()
        return {name: fitting(field, shared) for name, field in fields}
    if schema["type"] == "array":
        return [fitting(schema["items"], shared)]
    return {"string": "rain", "integer": schema.get("minimum", 1)}.get(
        schema["type"]
    )


def _followed(schema: Mapping[str, Any], shared: Mapping[str, Any]):
    """Replace a reference by what it names."""
    shared = schema.get("$defs", shared)
    if "$ref" in schema:
        schema = shared[schema["$ref"].rpartition("/")[2]]
    return schema, shared


# How to break each bound of a text or a number.
BROKEN = {
    "minLength": lambda number: "x" * (number - 1),
    "maxLength": lambda number: "x" * (number + 1),
    "minimum": lambda number: number - 1,
    "maximum": lambda number: number + 1,
}


def outside(schema: Mapping[str, Any], shared: Mapping[str, Any] = {}):
    """Yield replies that each break one bound, with the bound's name."""
    schema, shared = _followed(schema, shared)
    for option in schema.get("anyOf", ()):
        yield from outside(option, shared)
    for bound in BROKEN.keys() & schema.keys():
        yield bound, BROKEN[bound](schema[bound])
    # Only numbers of datasets and files have such a list.
    if schema.get("type") == "integer" and "enum" in schema:
        yield "enum", schema["enum"][-1] + 1
    yield from _outside_inner(schema, shared)


def _outside_inner(schema: Mapping[str, Any], shared: Mapping[str, Any]):
    """Break the count of a list, or a bound of what is inside."""
    if "items" in schema:
        [item] = fitting(schema, shared)
        for bound, more in {"minItems": -1, "maxItems": 1}.items():
            if bound in schema:
                yield bound, [item] * (schema[bound] + more)
        for bound, value in outside(schema["items"], shared):
            yield bound, [value]
    for name, field in schema.get("properties", {}).items():
        for bound, value in outside(field, shared):
            yield bound, {**fitting(schema, shared), name: value}


def good_reply(body: Mapping[str, Any]):
    """Reply with something that keeps to the form."""
    form = body["response_format"]["json_schema"]["schema"]
    return completion(json.dumps(fitting(form)))


def strict_reply(body: Mapping[str, Any], answer: Any = None):
    """Reply as such a service, or refuse the request.

    :param answer: the reply to a request that it takes
    """
    form = body["response_format"]["json_schema"]
    strict = form["strict"] is True and not faults(form["schema"])
    if not strict or body.get("temperature", 1) < 1:
        return refusal(400)
    return answer or good_reply(body)
