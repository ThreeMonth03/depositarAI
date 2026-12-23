"""Validate structured condition edits and compile the requested changes."""

from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from depositarai.catalog.policy import CATALOG_FIELDS
from depositarai.planning.contract import checked_query

from ..retrieval.schemas import QueryContext, RetrievalText
from ..shared.dates import Interval
from ..shared.schemas import StrictModel
from .catalog_edits import (
    CatalogEdit,
    CatalogInclude,
    CatalogValues,
    _catalog_values,
)
from .file_edits import (
    ExtensionEdit,
    FormatEdit,
    FormatValues,
    IncludeEdit,
    _unique,
)
from .planner_models import (
    CatalogGroup,
    ConditionGroup,
    PlaceEdit,
    TurnPlan,
)
from .wire_types import MapArea, SearchState


class InvalidCatalogConditionError(ValueError):
    """A submitted value does not exist in the catalog."""


def removable_conditions(state: SearchState) -> list[ConditionGroup]:
    """List whole applied groups. Clearing an OR group broadens the search."""
    groups = []
    if not state.has_search:
        return groups
    if state.time and (state.time.start or state.time.end):
        groups.append("time")
    if state.place:
        groups.append("place")
    for name in ("formats", "extensions", *CATALOG_FIELDS):
        if condition := getattr(state, name):
            groups.extend(
                f"{name}_{side}"
                for side in ("include", "exclude")
                if getattr(condition, side)
            )
    return groups


# A message can set the same years. The catalog has old maps from 1623 on. An
# earlier number is often an age or a count, as in 千年神木 and 1000 大企業.
MIN_CONDITION_YEAR = 1600
MAX_CONDITION_YEAR = 2100
ConditionYear = Annotated[
    int, Field(ge=MIN_CONDITION_YEAR, le=MAX_CONDITION_YEAR)
]


class SetConditionTime(StrictModel):
    group: Literal["time"]
    start_year: ConditionYear | None
    end_year: ConditionYear | None

    @model_validator(mode="after")
    def ordered_bounds(self):
        if self.start_year is None and self.end_year is None:
            raise ValueError("missing year")
        if (
            self.start_year is not None
            and self.end_year is not None
            and self.start_year > self.end_year
        ):
            raise ValueError("reversed years")
        return self

    def interval(self):
        return Interval(
            start=None
            if self.start_year is None
            else f"{self.start_year}-01-01",
            end=None if self.end_year is None else f"{self.end_year}-12-31",
        )


class SetConditionInclude(IncludeEdit):
    group: Literal["formats_include"]


class SetConditionExclude(StrictModel):
    group: Literal["formats_exclude"]
    values: FormatValues

    @field_validator("values")
    @classmethod
    def unique_exclusions(cls, value):
        return _unique(value)


class SetCatalogCondition(StrictModel):
    group: CatalogGroup
    values: CatalogValues

    @field_validator("values")
    @classmethod
    def checked_values(cls, value):
        return _catalog_values(value)


class SetMapArea(StrictModel):
    group: Literal["place"]
    area: MapArea


ConditionValue = Annotated[
    SetConditionTime
    | SetConditionInclude
    | SetConditionExclude
    | SetCatalogCondition
    | SetMapArea,
    Field(discriminator="group"),
]


class RemoveCondition(StrictModel):
    op: Literal["remove"]
    group: ConditionGroup


class SetCondition(StrictModel):
    op: Literal["update", "add"]
    value: ConditionValue


class RepeatCondition(StrictModel):
    op: Literal["repeat"]


ConditionEdit = Annotated[
    RemoveCondition | SetCondition | RepeatCondition,
    Field(discriminator="op"),
]


def _set_condition(plan, state, edit):
    value = edit.value
    if isinstance(value, SetMapArea):
        plan["place"] = PlaceEdit(place=value.area, place_source="map")
        return
    if isinstance(value, SetConditionTime):
        plan["time_op"], plan["time"] = "set", value.interval()
        return
    if isinstance(value, SetCatalogCondition):
        name, side = value.group.rsplit("_", 1)
        previous = getattr(getattr(state, name), side, [])
        values = (
            [*previous, *value.values] if edit.op == "add" else value.values
        )
        change = (
            CatalogInclude(mode="any", values=values)
            if side == "include"
            else values
        )
        plan[name] = CatalogEdit(
            **{"include": "keep", "exclude": "keep", side: change}
        )
        return
    field = value.group.removeprefix("formats_")
    previous = getattr(state.formats, field, [])
    values = [*previous, *value.values] if edit.op == "add" else value.values
    change = (
        IncludeEdit(
            mode=state.formats.mode
            if previous and edit.op == "add"
            else value.mode,
            values=values,
        )
        if isinstance(value, SetConditionInclude)
        else values
    )
    plan["formats"] = FormatEdit(
        **{"include": "keep", "exclude": "keep", field: change}
    )


def _remove_condition(plan, group):
    if group == "time":
        plan["time_op"] = "clear"
    elif group == "place":
        plan["place"] = PlaceEdit()
    else:
        field, side = group.rsplit("_", 1)
        model = {"formats": FormatEdit, "extensions": ExtensionEdit}.get(
            field, CatalogEdit
        )
        plan[field] = model(
            **{"include": "keep", "exclude": "keep", side: "clear"}
        )


class ConditionEditRequest(StrictModel):
    """Run one structured edit against the website's committed state."""

    edit: ConditionEdit
    state: SearchState
    retrieval_text: RetrievalText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The message that selected the results on the page.
    previous_message: str | None = Field(
        default=None,
        min_length=1,
        max_length=512,
        exclude_if=lambda value: value is None,
    )
    context: QueryContext | None = None
    top_k: int = Field(default=5, ge=1, le=20)

    @field_validator("previous_message")
    @classmethod
    def message_text(cls, value):
        return checked_query(value) if value is not None else None

    @property
    def query(self):
        return self.state.topic

    @property
    def message(self):
        """More of the same results follow the rules of the first ones.

        Any other edit starts a new list, which only the conditions select.
        """
        if isinstance(self.edit, RepeatCondition):
            return self.previous_message
        return None

    @model_validator(mode="after")
    def applicable_edit(self):
        edit = self.edit
        if isinstance(edit, RepeatCondition):
            self.plan().apply(self.state)
            return self
        group = (
            edit.group
            if isinstance(edit, RemoveCondition)
            else edit.value.group
        )
        exists = group in removable_conditions(self.state)
        if edit.op != "add" and not exists:
            raise ValueError("condition is absent")
        if edit.op == "add" and group == "time" and exists:
            raise ValueError("time already exists")
        self.plan().apply(self.state)
        return self

    def plan(self) -> TurnPlan:
        edit = self.edit
        patch: dict[str, Any] = {
            "time_op": "keep",
            "time": None,
            "formats": "keep",
        }
        if isinstance(edit, SetCondition):
            _set_condition(patch, self.state, edit)
        elif isinstance(edit, RemoveCondition):
            _remove_condition(patch, edit.group)
        return TurnPlan(action="refine", topic=None, **patch)
