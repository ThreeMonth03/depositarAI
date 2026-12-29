"""Validate structured condition edits and compile the requested changes."""

from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from depositarai.api.retrieval.schemas import (
    ConditionGroup,
    Conditions,
    QueryContext,
    RetrievalText,
)
from depositarai.api.shared.dates import Interval
from depositarai.api.shared.schemas import OMITTED, StrictModel
from depositarai.catalog.choices import CatalogGroup
from depositarai.catalog.query import (
    DEFAULT_TOP_K,
    MAX_QUERY_CHARS,
    MAX_TOP_K,
)

from .catalog_edits import GROUP_EDITS, CatalogInclude, CatalogValues
from .file_edits import FormatValues, IncludeEdit
from .turn_plan import PlaceEdit, TurnPlan, executed_plan
from .types import (
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
    CountSelection,
    DatasetId,
    InterfaceLocale,
    MapArea,
    SearchState,
    checked_optional_query,
)


class InvalidCatalogConditionError(ValueError):
    """A submitted value does not exist in the catalog."""


def removable_conditions(
    state: SearchState | Conditions,
) -> list[ConditionGroup]:
    """List whole applied groups. Clearing an OR group broadens the search."""
    groups = []
    if isinstance(state, SearchState) and not state.has_search:
        return groups
    if state.time and (state.time.start or state.time.end):
        groups.append("time")
    if state.place:
        groups.append("place")
    for name in GROUP_EDITS:
        if condition := getattr(state, name):
            groups.extend(
                f"{name}_{side}"
                for side in ("include", "exclude")
                if getattr(condition, side)
            )
    return groups


ConditionYear = Annotated[
    int, Field(ge=MIN_CONDITION_YEAR, le=MAX_CONDITION_YEAR)
]


class SetConditionTime(StrictModel):
    group: Literal["time"]
    start_year: ConditionYear | None
    end_year: ConditionYear | None
    # The same bounds, if one of them has a month or a day.
    period: Interval | None = OMITTED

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
        if period := self.period:
            years = (self.start_year, self.end_year)
            bounds = (period.start, period.end)
            if tuple(b and int(b[:4]) for b in bounds) != years:
                raise ValueError("a period of other years")
            if period.role != "coverage":
                raise ValueError("only the coverage can be edited")
        return self

    def interval(self):
        return self.period or Interval(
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


class SetCatalogCondition(StrictModel):
    group: CatalogGroup
    values: CatalogValues


class SetMapArea(StrictModel):
    group: Literal["place"]
    area: MapArea


class ChoosePlace(StrictModel):
    group: Literal["place_choice"]
    name: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    code: str = Field(pattern=r"^[0-9]{5}(?:[0-9]{3})?$")


ConditionValue = Annotated[
    SetConditionTime
    | SetConditionInclude
    | SetConditionExclude
    | SetCatalogCondition
    | SetMapArea
    | ChoosePlace,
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


class RestoreCondition(StrictModel):
    """The website has resolved the version within the visitor's session."""

    op: Literal["restore"]
    state: SearchState


ConditionEdit = Annotated[
    RemoveCondition | SetCondition | RepeatCondition | RestoreCondition,
    Field(discriminator="op"),
]


def _set_condition(
    plan: dict[str, Any], state: SearchState, edit: SetCondition
):
    value = edit.value
    if isinstance(value, ChoosePlace):
        _choose_place(plan, state, value)
        return
    if isinstance(value, SetMapArea):
        plan["place"] = PlaceEdit(place=value.area, place_source="map")
        return
    if isinstance(value, SetConditionTime):
        plan["time_op"], plan["time"] = "set", value.interval()
        return
    name, side = value.group.rsplit("_", 1)
    group = getattr(state, name)
    previous = getattr(group, side, []) if edit.op == "add" else []
    change: Any = [*previous, *value.values]
    if side == "include":
        # A value joins the group in force under the mode of that group.
        mode = group.mode if previous else getattr(value, "mode", "any")
        change = GROUP_EDITS[name][1](mode=mode, values=change)
    _edit_side(plan, value.group, change)


def _choose_place(
    plan: dict[str, Any], state: SearchState, value: ChoosePlace
):
    choice = state.place_choices.get(value.name)
    if not choice:
        raise ValueError("place choice is absent")
    for area in choice.areas:
        if area.partition(":")[2] == value.code:
            plan["place"] = PlaceEdit(
                place=area,
                place_choices={
                    name: other.model_copy(update={"topic": choice.topic})
                    for name, other in state.place_choices.items()
                    if name != value.name
                },
                place_source="text" if area.startswith("county:") else None,
            )
            plan["topic"] = choice.topic or None
            plan["browse"] = not choice.topic
            return
    raise ValueError("place was not offered")


def _edit_side(
    plan: dict[str, Any],
    group: ConditionGroup,
    change: Literal["clear"] | list[str] | IncludeEdit | CatalogInclude,
):
    name, side = group.rsplit("_", 1)
    edit, _ = GROUP_EDITS[name]
    plan[name] = edit(**{"include": "keep", "exclude": "keep", side: change})


def _remove_condition(plan: dict[str, Any], group: ConditionGroup):
    if group == "time":
        plan["time_op"] = "clear"
    elif group == "place":
        plan["place"] = PlaceEdit()
    else:
        _edit_side(plan, group, "clear")


class ConditionEditRequest(StrictModel):
    """Run one structured edit against the website's committed state."""

    locale: InterfaceLocale | None = OMITTED
    edit: ConditionEdit
    state: SearchState
    count_selection: CountSelection | None = OMITTED
    retrieval_text: RetrievalText | None = OMITTED
    # The message that selected the results on the page.
    previous_message: str | None = OMITTED
    # The datasets on the page, in order. Only "Load more" uses them.
    previous_dataset_ids: list[DatasetId] = Field(
        default_factory=list,
        max_length=MAX_TOP_K,
        exclude_if=lambda value: not value,
    )
    context: QueryContext | None = None
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_TOP_K)

    message_text = field_validator("previous_message")(checked_optional_query)

    @property
    def query(self):
        if isinstance(self.edit, RestoreCondition):
            return self.edit.state.topic
        return self.state.topic

    @property
    def message(self):
        """More of the same results follow the rules of the first ones.

        Any other edit starts a new list, which only the conditions select.
        """
        if isinstance(self.edit, RepeatCondition):
            return self.previous_message
        return None

    @property
    def shown_ids(self):
        """The cards that stay on the page when more of them follow."""
        more = isinstance(self.edit, RepeatCondition)
        return self.previous_dataset_ids if more else []

    @model_validator(mode="after")
    def applicable_edit(self):
        edit = self.edit
        if self.count_selection:
            if not isinstance(edit, (RestoreCondition, RepeatCondition)):
                raise ValueError("count selection needs a saved search")
            if self.plan().apply(self.state) != self.count_selection.scope:
                raise ValueError("count selection needs its saved search")
        if isinstance(edit, RestoreCondition):
            return self._restore(edit)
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

    def _restore(self, edit: RestoreCondition):
        if not self.state.has_search and not self.count_selection:
            raise ValueError("restore requires two searches")
        if not edit.state.has_search:
            raise ValueError("restore requires a saved search")
        if self.previous_message or self.previous_dataset_ids:
            raise ValueError("restore needs only the saved search")
        return self

    def plan(self) -> TurnPlan:
        edit = self.edit
        if isinstance(edit, RestoreCondition):
            return executed_plan(self.state, edit.state, "new_search")
        patch: dict[str, Any] = {
            "topic": None,
            "time_op": "keep",
            "time": None,
            "formats": "keep",
        }
        if isinstance(edit, SetCondition):
            _set_condition(patch, self.state, edit)
        elif isinstance(edit, RemoveCondition):
            _remove_condition(patch, edit.group)
        return TurnPlan(action="refine", **patch)
