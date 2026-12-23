"""Describe how a turn changed the committed search."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from depositarai.catalog.policy import CATALOG_FIELDS
from depositarai.planning.conditions import PLACE_KEY
from depositarai.planning.contract import checked_query

from ..retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
)
from ..shared.dates import Interval
from ..shared.schemas import StrictModel
from .catalog_edits import CatalogEdit
from .file_edits import (
    ExtensionEdit,
    FormatEdit,
    apply_format_edit,
    canonical_format_edit,
)
from .wire_types import (
    PLACE_FIELDS,
    LunarTime,
    PlaceAnchor,
    PlaceSource,
    SearchState,
)

SearchAction = Literal["new_search", "refine"]
CatalogGroup = Literal[
    "publisher_include",
    "publisher_exclude",
    "data_type_include",
    "data_type_exclude",
    "language_include",
    "language_exclude",
]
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
    """A question about one of the displayed cards, which changes nothing."""

    action: Literal["ask_about_identified_record", "needs_file_contents"]
    record_rank: int | None = Field(ge=1, le=20)
    continue_record_question: bool = Field(
        default=False, exclude_if=lambda value: not value
    )


class PlaceEdit(StrictModel):
    """Replace the area in force together with where it came from."""

    place: Annotated[str, Field(pattern=PLACE_KEY)] | None = None
    place_anchor: PlaceAnchor | None = None
    place_source: PlaceSource | None = None


class TurnPlan(StrictModel):
    """The edits between two committed searches, for execution and traces.

    A new search edits an empty state. A field that is not named keeps its
    value.
    """

    action: SearchAction
    topic: str | None = Field(max_length=512)
    browse: bool = Field(default=False, exclude_if=lambda value: not value)
    time_op: Literal["keep", "set", "clear", "lunar"]
    time: Interval | None
    lunar_time: LunarTime | None = None
    formats: Literal["keep", "clear"] | FormatEdit
    # Recorded plans can lack the extensions.
    extensions: Literal["keep", "clear"] | ExtensionEdit = "keep"
    publisher: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    data_type: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    language: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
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
