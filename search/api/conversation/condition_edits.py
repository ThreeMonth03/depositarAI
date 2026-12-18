"""Validate structured condition edits and compile the requested changes."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from search.catalog.policy import CATALOG_FIELDS
from search.planning.conditions import FormatName

from ..retrieval.schemas import QueryContext, RetrievalText
from ..shared.dates import Interval
from ..shared.schemas import StrictModel
from .calendar_ranges import range_text
from .catalog_edits import (
    CatalogEdit,
    CatalogInclude,
    CatalogValues,
    _catalog_values,
)
from .file_edits import (
    ConditionFormatEdit,
    ConditionIncludeEdit,
    ExtensionEdit,
    FormatValues,
    _unique,
)
from .planner_models import (
    CatalogConditionPlan,
    CatalogGroup,
    ConditionGroup,
    TurnPlan,
)
from .wire_types import MapArea, SearchState


class InvalidCatalogCondition(ValueError):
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


MIN_CONDITION_YEAR = 1900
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


class SetConditionInclude(ConditionIncludeEdit):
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


class ConditionChoice(StrictModel):
    """One explicitly stated time-and-format alternative."""

    time: Interval
    format: FormatName

    @field_validator("time")
    @classmethod
    def bounded_time(cls, value):
        if value.start is None or value.end is None:
            raise ValueError("condition choice needs both time bounds")
        return value

    def label(self):
        return (
            f"只看 {range_text(self.time.start, self.time.end)} {self.format}"
        )


class ChooseCondition(StrictModel):
    op: Literal["choose"]
    choice: ConditionChoice


class RepeatCondition(StrictModel):
    op: Literal["repeat"]


ConditionEdit = Annotated[
    RemoveCondition | SetCondition | ChooseCondition | RepeatCondition,
    Field(discriminator="op"),
]


def choose_formats(state, formats):
    excluded = state.formats.exclude if state.formats else []
    remaining = [item for item in excluded if item not in formats]
    return ConditionFormatEdit(
        include=ConditionIncludeEdit(mode="any", values=formats),
        exclude=remaining or "clear",
    )


def _set_condition(plan, state, edit):
    value = edit.value
    if isinstance(value, SetMapArea):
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
        ConditionIncludeEdit(
            mode=state.formats.mode
            if previous and edit.op == "add"
            else value.mode,
            values=values,
        )
        if isinstance(value, SetConditionInclude)
        else values
    )
    plan["formats"] = ConditionFormatEdit(
        **{"include": "keep", "exclude": "keep", field: change}
    )


class ConditionEditRequest(StrictModel):
    """Run one structured edit against the website's committed state."""

    edit: ConditionEdit
    state: SearchState
    retrieval_text: RetrievalText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    context: QueryContext | None = None
    top_k: int = Field(default=5, ge=1, le=20)

    @property
    def query(self):
        return self.state.topic

    @model_validator(mode="after")
    def applicable_edit(self):
        edit = self.edit
        if isinstance(edit, (ChooseCondition, RepeatCondition)):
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

    def apply_area(self, state):
        edit = self.edit
        if isinstance(edit, SetCondition) and isinstance(
            edit.value, SetMapArea
        ):
            return state.model_copy(
                update={"place": edit.value.area, "place_anchor": None}
            )
        if isinstance(edit, RemoveCondition) and edit.group == "place":
            return state.model_copy(
                update={"place": None, "place_anchor": None}
            )
        return state

    def plan(self) -> TurnPlan:
        edit = self.edit
        patch = {"time_op": "keep", "time": None, "formats": "keep"}
        if isinstance(edit, SetCondition):
            _set_condition(patch, self.state, edit)
        elif isinstance(edit, ChooseCondition):
            patch.update(
                time_op="set",
                time=edit.choice.time,
                formats=choose_formats(self.state, [edit.choice.format]),
            )
        elif isinstance(edit, RemoveCondition):
            if edit.group == "time":
                patch["time_op"] = "clear"
            elif edit.group != "place":
                field, side = edit.group.rsplit("_", 1)
                model = {
                    "formats": ConditionFormatEdit,
                    "extensions": ExtensionEdit,
                }.get(field, CatalogEdit)
                sides = {"include": "keep", "exclude": "keep", side: "clear"}
                patch[field] = model(**sides)
        plan_type = (
            CatalogConditionPlan
            if any(name in patch for name in CATALOG_FIELDS)
            else TurnPlan
        )
        return plan_type(action="refine", topic=None, reason="none", **patch)
