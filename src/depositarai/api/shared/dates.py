"""Checked civil dates used by the planner and coverage compiler."""

from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from depositarai.planning.conditions import validate_conditions
from depositarai.planning.predicates import date_bounds

from .schemas import StrictModel


class Interval(StrictModel):
    model_config = ConfigDict(frozen=True)

    start: str | None = Field(max_length=10)
    end: str | None = Field(max_length=10)
    role: Literal["coverage", "published", "modified", "record_period"] = (
        Field(default="coverage", exclude_if=lambda role: role == "coverage")
    )

    @model_validator(mode="after")
    def dates(self):
        self.compile()
        return self

    def compile(self):
        return validate_conditions(
            {"time": {"start": self.start, "end": self.end}}
        )["time"]

    @property
    def precision(self):
        return tuple(
            date_bounds(endpoint)[2] if endpoint else None
            for endpoint in (self.start, self.end)
        )
