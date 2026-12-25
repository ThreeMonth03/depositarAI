"""Describe how a turn changed the committed search."""

from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import Field, model_validator

from depositarai.api.retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from depositarai.api.shared.dates import Interval
from depositarai.api.shared.schemas import OMITTED, StrictModel, with_choices
from depositarai.catalog.choices import CATALOG_FIELDS, CatalogGroup
from depositarai.catalog.query import MAX_TOP_K
from depositarai.conditions.query import PLACE_KEY
from depositarai.query_text import checked_query

from .catalog_edits import GROUP_EDITS, CatalogEdit, CatalogInclude
from .file_edits import (
    ExtensionEdit,
    ExtensionInclude,
    FormatEdit,
    IncludeEdit,
    apply_format_edit,
    canonical_format_edit,
)
from .types import (
    MAX_SAVED_SEARCHES,
    PLACE_FIELDS,
    LunarTime,
    PlaceAnchor,
    PlaceSource,
    SearchState,
)

SearchAction = Literal["new_search", "refine"]
ConditionGroup = Literal[
    "time",
    "place",
    "formats_include",
    "formats_exclude",
    "extensions_include",
    "extensions_exclude",
    CatalogGroup,
]


class CatalogTurnPlan(StrictModel):
    """A question about a dataset, which changes nothing."""

    action: Literal[
        "ask_about_identified_record",
        "needs_file_contents",
        "ask_about_earlier_search",
    ]
    earlier_search: int | None = Field(
        default=None,
        ge=1,
        le=MAX_SAVED_SEARCHES,
        exclude_if=lambda value: value is None,
    )
    record_rank: int | None = Field(ge=1, le=MAX_TOP_K)
    continue_record_question: bool = Field(
        default=False, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def one_list(self):
        earlier = self.earlier_search is not None
        if earlier != (self.action == "ask_about_earlier_search"):
            raise ValueError("earlier search requires its own action")
        if earlier and self.record_rank is not None:
            raise ValueError("earlier search cannot name a displayed card")
        return self


class PlaceEdit(StrictModel):
    """Replace the area in force together with where it came from."""

    place: Annotated[str, Field(pattern=PLACE_KEY)] | None = None
    place_anchor: PlaceAnchor | None = None
    place_source: PlaceSource | None = None


@with_choices(CatalogEdit | None, OMITTED)
class TurnPlan(StrictModel):
    """The edits between two committed searches, for execution and traces.

    A new search edits an empty state. A field that is not named keeps its
    value.
    """

    action: SearchAction
    topic: str | None
    browse: bool = Field(default=False, exclude_if=lambda value: not value)
    time_op: Literal["keep", "set", "clear", "lunar"]
    time: Interval | None
    lunar_time: LunarTime | None = None
    formats: Literal["keep", "clear"] | FormatEdit
    # Recorded plans can lack the extensions.
    extensions: Literal["keep", "clear"] | ExtensionEdit = "keep"
    place: PlaceEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reason: Literal["none"] = "none"

    @model_validator(mode="after")
    def coherent(self):
        if self.topic is not None:
            self.topic = checked_query(self.topic)
        if (self.time_op == "set") != (self.time is not None):
            raise ValueError("time operation mismatch")
        if (self.time_op == "lunar") != (self.lunar_time is not None):
            raise ValueError("lunar operation mismatch")
        self.formats = canonical_format_edit(self.formats)
        self.extensions = canonical_format_edit(self.extensions)
        if self.browse and self.topic:
            raise ValueError("browse has no topic")
        if self.action == "new_search" and not (self.topic or self.browse):
            raise ValueError("new search needs topic")
        return self

    def apply(self, previous: SearchState) -> SearchState:
        state = SearchState() if self.action == "new_search" else previous
        patch = {
            "formats": apply_format_edit(state.formats, self.formats),
            "extensions": apply_format_edit(
                state.extensions, self.extensions, ExtensionCondition
            ),
        }
        if self.topic is not None or self.browse:
            patch |= {"topic": self.topic or "", "browse": self.browse}
        if self.time_op != "keep":
            patch |= {"time": self.time, "unapplied_time": self.lunar_time}
        for name in CATALOG_FIELDS:
            if edit := getattr(self, name):
                patch[name] = apply_format_edit(
                    getattr(state, name), edit, CatalogCondition
                )
        if self.place is not None:
            patch |= {name: getattr(self.place, name) for name in PLACE_FIELDS}
        state = state.updated(patch)
        if not state.has_search:
            raise ValueError("refinement needs an existing search")
        return state


CommittedPlan = TurnPlan | CatalogTurnPlan


def executed_plan(
    previous: SearchState, state: SearchState, action: SearchAction
) -> TurnPlan:
    """Return the edits that turn the previous search into this one."""
    base = SearchState() if action == "new_search" else previous
    subject = (state.topic, state.browse) != (base.topic, base.browse)
    edits = {
        name: _group_edit(getattr(base, name), getattr(state, name), *kinds)
        for name, kinds in GROUP_EDITS.items()
    }
    place = PlaceEdit(**{name: getattr(state, name) for name in PLACE_FIELDS})
    moved = any(
        getattr(state, name) != getattr(base, name) for name in PLACE_FIELDS
    )
    return TurnPlan.model_validate(
        {
            "action": action,
            "topic": state.topic if subject and state.topic else None,
            "browse": subject and state.browse,
            "place": place if moved else None,
            **_time_edit(base, state),
            **{
                name: edit
                for name, edit in edits.items()
                if name in {"formats", "extensions"} or edit != "keep"
            },
        }
    )


def _time_edit(base: SearchState, state: SearchState):
    operation = "clear"
    if (base.time, base.unapplied_time) == (state.time, state.unapplied_time):
        return {"time_op": "keep", "time": None}
    if state.time:
        operation = "set"
    elif state.unapplied_time:
        operation = "lunar"
    return {
        "time_op": operation,
        "time": state.time,
        "lunar_time": state.unapplied_time,
    }


def _group_edit(
    base: FormatCondition | ExtensionCondition | CatalogCondition | None,
    group: FormatCondition | ExtensionCondition | CatalogCondition | None,
    edit: Callable[..., FormatEdit | ExtensionEdit | CatalogEdit],
    include: Callable[..., IncludeEdit | ExtensionInclude | CatalogInclude],
):
    if base == group:
        return "keep"
    if group is None:
        return edit(include="clear", exclude="clear")
    return edit(
        include=include(mode=group.mode, values=group.include)
        if group.include
        else "clear",
        exclude=list(group.exclude) or "clear",
    )
