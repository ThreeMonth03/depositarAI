"""Define committed search state and conversation request models."""

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, field_validator, model_validator

from search.planning.conditions import (
    MAP_AREA,
    PLACE_KEY,
    checked_map_area,
    is_map_area,
)
from search.planning.contract import checked_query

from ..retrieval.schemas import (
    CatalogConditions,
    ExtensionCondition,
    FormatCondition,
    QueryContext,
    RetrievalText,
)
from ..shared.dates import Interval
from ..shared.schemas import StrictModel
from .decisions import PlaceAnchor, ShownPeriod, ShownPlace


class LunarTime(StrictModel):
    """Literal search text, never an executable date interval."""

    calendar: Literal["lunar"]
    text: str = Field(min_length=1, max_length=128)

    @field_validator("text")
    @classmethod
    def literal_text(cls, value):
        return checked_query(value)


MapArea = Annotated[
    str, Field(pattern=rf"^{MAP_AREA}$"), AfterValidator(checked_map_area)
]


PlaceSource = Literal["map", "text"]


PLACE_FIELDS = ("place", "place_anchor", "place_source")


class StoredConditions(CatalogConditions):
    """Catalog conditions shared with the session sidecar."""

    place: Annotated[str, Field(pattern=PLACE_KEY)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    place_source: PlaceSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    place_anchor: PlaceAnchor | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class SearchState(StoredConditions):
    topic: str = Field(default="", max_length=512)
    browse: bool = Field(default=False, exclude_if=lambda value: not value)
    time: Interval | None = None
    formats: FormatCondition | None = None
    extensions: ExtensionCondition | None = None
    unapplied_time: LunarTime | None = None

    @property
    def has_search(self):
        return bool(self.topic or self.browse)

    @property
    def has_map_area(self):
        # Boxes came from the map even in records without provenance.
        return (self.place or "").startswith("bbox:") or (
            self.place_source == "map" and is_map_area(self.place)
        )

    def with_place(
        self, area, anchor=None, *, source: PlaceSource | None = "text"
    ):
        """Replace the area and its provenance together."""
        return SearchState.model_validate(
            {
                **self.model_dump(),
                "place": area,
                "place_anchor": anchor,
                "place_source": source if is_map_area(area) else None,
            }
        )

    @model_validator(mode="after")
    def exclusive_time(self):
        if self.browse and self.topic:
            raise ValueError("catalog browse cannot have a topic")
        if self.time is not None and self.time.role != "coverage":
            raise ValueError("only coverage can be applied as a time filter")
        if self.time is not None and self.unapplied_time is not None:
            raise ValueError(
                "cannot apply civil and unresolved lunar time together"
            )
        return self

    @field_validator("place")
    @classmethod
    def map_bounds(cls, value):
        return checked_map_area(value) if is_map_area(value) else value

    @field_validator("topic")
    @classmethod
    def topic_text(cls, value):
        return checked_query(value) if value else value


DatasetId = Annotated[
    str, Field(pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
]


class EligibilityCheck(StrictModel):
    """Check the datasets a saved reply would publish."""

    dataset_ids: list[DatasetId] = Field(min_length=1, max_length=20)


class EligibilityReply(StrictModel):
    status: Literal["eligible", "ineligible", "unavailable"]


class TurnRequest(StrictModel):
    query: str = Field(min_length=1, max_length=512)
    # The BFF supplies the literal reply when it resolves a displayed choice.
    submitted_query: str | None = Field(default=None, exclude=True)
    map_area: MapArea | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    state: SearchState = Field(default_factory=SearchState)
    pending: str | None = Field(default=None, max_length=512)
    context: QueryContext | None = None
    top_k: int = Field(default=5, ge=1, le=20)
    previous_search: RetrievalText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    previous_dataset_ids: list[DatasetId] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    relevant_dataset_ids: list[DatasetId] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    focused_dataset_id: DatasetId | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    record_question: str | None = Field(
        default=None, max_length=512, exclude_if=lambda value: value is None
    )
    # Set by the BFF after it verifies the session-bound refusal.
    scope_override: bool = Field(
        default=False, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def override_requires_initial_search(self):
        if self.scope_override and (self.state.topic or self.pending):
            raise ValueError("scope override requires an initial search")
        return self

    @field_validator("query", "submitted_query", "pending", "record_question")
    @classmethod
    def query_text(cls, value):
        return checked_query(value) if value is not None else None


class ShownRecord(StrictModel):
    rank: int = Field(ge=1, le=20)
    dataset_id: DatasetId
    title: str = Field(max_length=250)


class PlanRequest(TurnRequest):
    """A turn as the engine hands it to the planner.

    value_question is the engine's closed cue reading, and retry_after the
    reason to retry this turn's first plan; neither is client
    input: the public API reads a TurnRequest, which forbids both fields.
    The planner receives them as program notes, not as part of the
    untrusted turn.
    """

    previous_search: None = Field(default=None, exclude=True)
    previous_dataset_ids: list[DatasetId] = Field(
        default_factory=list, max_length=0, exclude=True
    )
    scope_override: Literal[False] = Field(default=False, exclude=True)
    relevant_dataset_ids: list[DatasetId] = Field(
        default_factory=list, exclude=True
    )
    focused_dataset_id: None = Field(default=None, exclude=True)
    shown_records: list[ShownRecord] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    focused_record_rank: int | None = Field(
        default=None, ge=1, le=20, exclude_if=lambda value: value is None
    )
    shown_places: list[ShownPlace] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    shown_periods: list[ShownPeriod] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    # Read mentions from the user's wording when calendar preparation
    # rewrites the query shown to the planner.
    mention_query: str | None = Field(
        default=None, max_length=512, exclude_if=lambda value: value is None
    )
    value_question: bool = False
    retry_after: (
        Literal[
            "planner_incomplete",
            "planner_invalid_output",
            "planner_incomplete_topic",
            "planner_initial_condition",
            "planner_condition_evidence",
            "planner_search_repair",
        ]
        | None
    ) = None
