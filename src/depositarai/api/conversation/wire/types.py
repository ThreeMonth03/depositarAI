"""Define committed search state and conversation request models."""

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

from depositarai.api.retrieval.schemas import (
    CatalogConditions,
    ExtensionCondition,
    FormatCondition,
    QueryContext,
    RetrievalText,
)
from depositarai.api.retrieval.schemas import DatasetId as DatasetId
from depositarai.api.shared.dates import Interval
from depositarai.api.shared.schemas import OMITTED, StrictModel
from depositarai.catalog.choices import CatalogField
from depositarai.catalog.query import (
    DEFAULT_TOP_K,
    MAX_QUERY_CHARS,
    MAX_TOP_K,
)
from depositarai.conditions.query import (
    MAP_AREA,
    PLACE_KEY,
    RecordText,
    checked_map_area,
    is_map_area,
)
from depositarai.query_text import checked_message, checked_query

from .agent_settings import Name

# A message can set the same years. The catalog has old maps from 1623 on. An
# earlier number is often an age or a count, as in 千年神木 and 1000 大企業.
MIN_CONDITION_YEAR = 1600
MAX_CONDITION_YEAR = 2100


def checked_optional_query(value: str | None):
    return checked_query(value) if value is not None else None


class LunarTime(StrictModel):
    """Literal search text, never an executable date interval."""

    calendar: Literal["lunar"]
    text: str = Field(min_length=1, max_length=128)

    @field_validator("text")
    @classmethod
    def literal_text(cls, value: str):
        return checked_query(value)


MapArea = Annotated[
    str, Field(pattern=rf"^{MAP_AREA}$"), AfterValidator(checked_map_area)
]


PlaceSource = Literal["map", "text"]


class PlaceAnchor(StrictModel):
    """The place that an earlier turn measured its area from."""

    key: str = Field(
        max_length=128, pattern=r"^(?:near|county|prefer|radius|region):[^:]+$"
    )
    source: Literal["turn", "committed_area", "record"]
    confidence: Literal["verified"] = "verified"


class PlaceOptions(StrictModel):
    """The subject and area keys that a choice in this search can set."""

    topic: str = Field(max_length=MAX_QUERY_CHARS)
    areas: list[Annotated[str, Field(pattern=PLACE_KEY)]] = Field(min_length=2)


PLACE_FIELDS = ("place", "place_anchor", "place_source", "place_choices")


class SearchState(CatalogConditions):
    place_choices: dict[str, PlaceOptions] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    place: Annotated[str, Field(pattern=PLACE_KEY)] | None = OMITTED
    place_source: PlaceSource | None = OMITTED
    place_anchor: PlaceAnchor | None = OMITTED
    topic: str = ""
    # List the catalog by date without a topic, applying any conditions.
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

    def updated(self, patch: Mapping[str, Any]):
        """Return a validated copy with the named fields replaced."""
        return SearchState.model_validate({**self.model_dump(), **patch})

    def with_place(
        self, area: str | None, *, source: PlaceSource | None = "text"
    ):
        """Replace the area and its provenance together."""
        return self.updated(
            {
                "place": area,
                "place_choices": {},
                "place_anchor": None,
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
    def map_bounds(cls, value: str | None):
        return (
            checked_map_area(value) if value and is_map_area(value) else value
        )

    @field_validator("topic")
    @classmethod
    def topic_text(cls, value: str):
        return checked_query(value) if value else value


CountKind = Literal["count", "top_publisher", "years"]
CountField = Literal["time", "place", "formats", "extensions", CatalogField]


class CountSelection(StrictModel):
    """The resolved criteria of a count, without its old total or rows."""

    scope: SearchState
    forms: list[str]
    reference: bool
    quoted: list[str]
    basis: str
    lang: Annotated[int, Field(ge=0, le=1)]
    kind: CountKind = Field(
        default="count", exclude_if=lambda value: value == "count"
    )
    translation_failed: bool = Field(
        default=False, exclude_if=lambda value: not value
    )
    added_fields: list[CountField] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )


def translation_note(failed: bool, lang: int):
    if not failed:
        return ""
    return (
        "這次無法翻譯，只計算你寫的詞。",
        " Your words couldn't be translated this time, so only they"
        " were counted.",
    )[lang]


def downgrade_count(data: dict[str, Any]):
    """Remove count-page details for a contract 39 reader."""
    if count := data.get("count_selection"):
        data["count_selection"] = {
            name: value
            for name, value in count.items()
            if name not in {"kind", "translation_failed", "added_fields"}
        }


class ConditionChanges(StrictModel):
    """What a message did to the conditions, as states without a topic."""

    added: SearchState
    removed: SearchState
    kept: SearchState


class EligibilityCheck(StrictModel):
    """Check the datasets a saved reply would publish."""

    dataset_ids: list[DatasetId] = Field(min_length=1, max_length=MAX_TOP_K)


class EligibilityReply(StrictModel):
    status: Literal["eligible", "ineligible", "unavailable"]


class DatasetRequest(StrictModel):
    dataset_id: DatasetId


class BothLanguages(StrictModel):
    zh: str
    en: str


CheckedEntry = Literal[
    "licence",
    "notes",
    "formats",
    "time",
    "place",
    "process",
    "tags",
    "publisher",
    "language",
    "data_type",
]


class FoundFact(StrictModel):
    """A passage of the record that states an entry that is missing."""

    quote: str
    place: RecordText
    # The name of the file, for its description and its text.
    file: str


class CheckedItem(StrictModel):
    state: Literal["stated", "read", "missing", "unreadable"]
    words: BothLanguages
    source: Literal["", "title", "text", "files", "coordinates"]
    # A language model found it, and it changes neither state nor score.
    found: FoundFact | None = OMITTED


class FileColumns(StrictModel):
    files: list[str]
    columns: list[str]
    count: int | None
    named: bool


class DatasetCheck(StrictModel):
    """How complete the description of one dataset is."""

    title: str
    url: str
    publisher: str
    modified: str
    file_count: int
    rules: int
    score: float
    # All ten of them.
    items: dict[CheckedEntry, CheckedItem] = Field(min_length=10)
    missing: list[CheckedEntry]
    tables: list[FileColumns]


class DatasetReply(StrictModel):
    status: Literal["ok", "not_found", "unavailable"]
    check: DatasetCheck | None = None

    @model_validator(mode="after")
    def _has_a_check_if_ok(self):
        if (self.status == "ok") != (self.check is not None):
            raise ValueError("a check comes with ok, and only then")
        return self


class PreviousAnswer(StrictModel):
    """The message before, if an agent answered it."""

    message: str = Field(max_length=MAX_QUERY_CHARS)
    agent: Name


MAX_SAVED_SEARCHES = 5
MAX_SAVED_TOPIC_CHARS = 128
EVERY_DATASET = "all datasets"
SavedTopic = Annotated[
    str, Field(min_length=1, max_length=MAX_SAVED_TOPIC_CHARS)
]


InterfaceLocale = Literal["zh-TW", "en"]


class TurnRequest(StrictModel):
    locale: InterfaceLocale | None = OMITTED
    # The reader's capabilities come from the HTTP header, not the body.
    _count_pages: bool = PrivateAttr(default=True)
    query: str
    earlier_topics: list[SavedTopic] = Field(
        default_factory=list,
        max_length=MAX_SAVED_SEARCHES,
        exclude_if=lambda value: not value,
    )
    # The searches that a message can return to, the latest first.
    earlier_searches: list[SearchState] = Field(
        default_factory=list,
        max_length=MAX_SAVED_SEARCHES,
        exclude_if=lambda value: not value,
    )
    map_area: MapArea | None = OMITTED
    state: SearchState = Field(default_factory=SearchState)
    context: QueryContext | None = None
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_TOP_K)
    previous_search: RetrievalText | None = OMITTED
    previous_count: CountSelection | None = OMITTED
    previous_dataset_ids: list[DatasetId] = Field(
        default_factory=list,
        max_length=MAX_TOP_K,
        exclude_if=lambda value: not value,
    )
    focused_dataset_id: DatasetId | None = OMITTED
    record_question: str | None = OMITTED
    # Set by the website server after it verifies the session-bound refusal.
    scope_override: bool = Field(
        default=False, exclude_if=lambda value: not value
    )
    # The planner model judged the refused message: its words may be stored.
    judged: bool = Field(default=False, exclude_if=lambda value: not value)
    # Whom the visitor chose: an agent, or "search" for no agent.
    agent: Name | None = OMITTED
    previous_answer: PreviousAnswer | None = OMITTED

    @model_validator(mode="after")
    def override_requires_initial_search(self):
        if self.previous_count and self.previous_count.scope != self.state:
            raise ValueError("previous count needs its saved search")
        earlier = self.earlier_topics or self.earlier_searches
        if earlier and not self.state.has_search:
            raise ValueError("earlier searches require a current search")
        if self.scope_override and self.state.topic:
            raise ValueError("scope override requires an initial search")
        return self

    @property
    def message(self):
        """The typed words that the rules for the results read."""
        return self.query

    @field_validator("query")
    @classmethod
    def message_text(cls, value: str):
        return checked_message(value)

    query_text = field_validator("record_question")(checked_optional_query)


class ShownRecord(StrictModel):
    rank: int = Field(ge=1, le=MAX_TOP_K)
    dataset_id: DatasetId
    title: str = Field(max_length=250)
    file_count: int | None = Field(default=None, ge=0)
