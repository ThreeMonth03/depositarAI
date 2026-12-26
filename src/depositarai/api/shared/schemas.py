"""Strict validation and feedback contracts shared by the API and BFF."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, create_model

from depositarai.catalog.choices import CATALOG_FIELDS

_JSON_TYPES = {
    "object": dict,
    "string": str,
    "integer": int,
    "array": list,
    "boolean": bool,
    "null": type(None),
}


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
    if type(value) is not _JSON_TYPES[kind]:
        return False
    if "enum" in schema:
        return value in schema["enum"]
    if kind == "string":
        return (
            schema.get("minLength", 0)
            <= len(value)
            <= schema.get("maxLength", len(value))
        )
    if kind == "integer":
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
        matches_schema(item, schema["items"], definitions) for item in value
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


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


# An object leaves out a field with this default while it is None.
OMITTED = Field(default=None, exclude_if=lambda value: value is None)
_Model = TypeVar("_Model", bound=BaseModel)


def with_choices(kind: Any, default: Any, suffixes: Sequence[str] = ("",)):
    """Add a field to the model for each choice that the catalog declares."""

    def extend(model: type[_Model]) -> type[_Model]:
        fields: dict[str, Any] = {
            name + suffix: (kind, default)
            for name in CATALOG_FIELDS
            for suffix in suffixes
        }
        return create_model(
            model.__name__,
            __base__=model,
            __doc__=model.__doc__,
            __module__=model.__module__,
            **fields,
        )

    return extend


FeedbackAction = Literal["helpful", "not_helpful", "not_relevant"]


@dataclass(frozen=True)
class Feedback:
    turn_version: int
    rank: int | None
    action: FeedbackAction

    @property
    def target(self) -> str:
        # Zero identifies the answer. Committed card ranks start at one.
        return f"{self.turn_version}:{self.rank or 0}"

    def upsert(
        self, choices: dict[str, FeedbackAction]
    ) -> FeedbackAction | None:
        target = self.target
        previous = choices.get(target)
        choices[target] = self.action
        return previous
