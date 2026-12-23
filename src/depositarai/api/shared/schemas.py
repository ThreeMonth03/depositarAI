"""Strict validation and feedback contracts shared by the API and BFF."""

from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, create_model

from depositarai.catalog.choices import CATALOG_FIELDS

from .catalog_limits import DISPLAY_STRING_LIMITS as DISPLAY_STRING_LIMITS


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


# An object leaves out a field with this default while it is None.
OMITTED = Field(default=None, exclude_if=lambda value: value is None)
_Model = TypeVar("_Model", bound=BaseModel)


def with_choices(kind: Any, default: Any, suffixes=("",)):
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
