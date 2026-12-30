"""Check a value against the JSON Schema features of model requests."""

from collections.abc import Mapping
from typing import Any

from depositarai.serialization import strict_json

_JSON_TYPES = {
    "object": {dict},
    "string": {str},
    "integer": {int},
    "number": {int, float},
    "array": {list},
    "boolean": {bool},
    "null": {type(None)},
}
# Why a whole reply of a model service counts as incomplete. With the second
# one, only a length, a count or a range is wrong.
OUTSIDE_SCHEMA = "outside_schema"
OVER_LIMITS = "over_limits"


def text_matches(text: str, schema: Mapping[str, Any]) -> bool:
    """Check a reply that should be JSON and keep to its schema."""
    try:
        return matches_schema(strict_json(text.encode()), schema)
    except (ValueError, RecursionError, LookupError, TypeError):
        return False


def matches_schema(
    value: Any,
    schema: Mapping[str, Any],
    definitions: Mapping[str, Any] | None = None,
) -> bool:
    """Check the JSON Schema features used by the answer model."""
    refs: Mapping[str, Any] = (
        schema.get("$defs", {}) if definitions is None else definitions
    )
    if "$ref" in schema:
        name = schema["$ref"].removeprefix("#/$defs/")
        return matches_schema(value, refs[name], refs)
    if "anyOf" in schema:
        return any(
            matches_schema(value, option, refs) for option in schema["anyOf"]
        )
    kind = schema.get("type")
    if kind is None:
        return True
    if type(value) not in _JSON_TYPES[kind]:
        return False
    if "enum" in schema:
        return value in schema["enum"]
    if kind == "string":
        return (
            schema.get("minLength", 0)
            <= len(value)
            <= schema.get("maxLength", len(value))
        )
    if kind in ("integer", "number"):
        return (
            schema.get("minimum", value)
            <= value
            <= schema.get("maximum", value)
        )
    if kind == "array":
        return _matches_array(value, schema, refs)
    return kind != "object" or _matches_object(value, schema, refs)


def _matches_array(
    value: list[Any],
    schema: Mapping[str, Any],
    definitions: Mapping[str, Any],
):
    return schema.get("minItems", 0) <= len(value) <= schema.get(
        "maxItems", len(value)
    ) and all(
        matches_schema(item, schema.get("items", {}), definitions)
        for item in value
    )


def _matches_object(
    value: dict[str, Any],
    schema: Mapping[str, Any],
    definitions: Mapping[str, Any],
):
    fields = schema.get("properties", {})
    return (
        value.keys() >= set(schema.get("required", ()))
        and (
            schema.get("additionalProperties", True)
            or value.keys() <= fields.keys()
        )
        and all(
            matches_schema(value[name], fields[name], definitions)
            for name in fields.keys() & value.keys()
        )
    )
