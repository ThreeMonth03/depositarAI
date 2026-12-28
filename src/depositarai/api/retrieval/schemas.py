"""Internal retrieval inputs and the result embedded in a conversation turn."""

from collections.abc import Mapping, Sequence
from typing import Annotated, Literal, get_args

from pydantic import (
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from depositarai.api.shared.catalog_limits import (
    MAX_CARD_LANGUAGES,
    MAX_MATCHED_RESOURCES,
    MAX_MATCHING_COLUMNS,
)
from depositarai.api.shared.schemas import OMITTED, StrictModel, with_choices
from depositarai.catalog.choices import (
    CATALOG_FIELDS,
    CatalogField,
    CatalogGroup,
)
from depositarai.catalog.errors import UnsafeQueryError
from depositarai.catalog.formats import MAX_EXTENSION_CHARS
from depositarai.catalog.policy import (
    MAX_CATALOG_LABEL,
    MAX_DOCUMENTS,
    MAX_FACET_OPTIONS,
    InferredLanguage,
    catalog_label,
)
from depositarai.catalog.query import (
    DEFAULT_TOP_K,
    MAX_ALTERNATES,
    MAX_QUERY_CHARS,
    MAX_TOP_K,
    normalize_query,
)
from depositarai.catalog.resources import (
    MAX_COLUMNS,
    MAX_CSV_COLUMNS,
    MAX_EXCERPT_CHARS,
    MAX_HEADER_LINE,
    MAX_RESOURCE_NAME_CHARS,
    MAX_RESOURCES,
    MAX_ROW_CHARS,
    MAX_URL_CHARS,
    card_resources,
    is_publisher_url,
    resource_url,
)
from depositarai.ckan_ids import DOI_TEXT, UUID_PATTERN
from depositarai.conditions.clock import normalize_context
from depositarai.conditions.predicates import (
    MAX_GROUP_VALUES,
    checked_catalog_group,
    combine,
)
from depositarai.conditions.query import (
    PLACE_KEY,
    FormatName,
    is_area_preference,
    validate_conditions,
)

from .card_fields import (
    MAX_CITATION_DOI,
    MAX_CITATION_TEXT,
    validate_card_licence,
    validate_card_presentation,
    validate_published_languages,
    validate_temporal_coverage,
)

# Calibrated 2026-12-13 for reranker revision 828765652b05 on 98 fixed
# development pools judged by models. Fit an absolute floor and a margin
# from the pool's best logit on a half-point grid. Assign pools round robin
# in SHA-256 pool-ID order. On each training split, minimize grade 1/2 misses
# plus grade-0 promotions subject to the baseline grade-0 rate, visible
# anchor coverage and notice constraints. Refit on all development pools
# for serving. All pools come from depositar's catalog. Another catalog or
# another revision of the model needs its own calibration.
CALIBRATED_RELEVANCE_FLOOR = -10.0
RELEVANCE_MARGIN = 8.0


def relevance_cutoff(best_score: float):
    """Return the lowest score of a relevant dataset in this search."""
    return max(CALIBRATED_RELEVANCE_FLOOR, best_score - RELEVANCE_MARGIN)


def valid_relevance_prefix(
    scores: Sequence[float], count: int | None, cutoff: float | None = None
):
    """Check the score bands, allowing one evidence-backed first card."""
    if count is None or not 0 <= count <= len(scores):
        return False
    # An exact lookup can put a low score first without changing it.
    # With cutoff -6 and count 2, [-18, 2] passes but [2, -18] fails.
    relevant, weaker = scores[1:count], scores[count:]
    if count == 0 and cutoff is None:
        # Even the best score of the search was below the floor.
        cutoff = CALIBRATED_RELEVANCE_FLOOR
    if cutoff is not None:
        return all(score >= cutoff for score in relevant) and all(
            score < cutoff for score in weaker
        )
    # Archived and serialized cards can omit the pool's best score. Check
    # the lowest possible cutoff and that one cutoff could separate the bands.
    lowest = relevance_cutoff(max(scores))
    return all(score >= lowest for score in relevant) and (
        not relevant or not weaker or max(weaker) < min(relevant)
    )


class QueryContext(StrictModel):
    reference_time: str = Field(
        max_length=40, description="Offset-aware RFC3339 reference instant."
    )
    timezone: str = Field(
        max_length=64, description="IANA timezone, e.g. Asia/Taipei."
    )

    @model_validator(mode="after")
    def valid_clock(self):
        normalize_context(self.model_dump())
        return self


class ContextUsed(QueryContext):
    local_datetime: str
    reference_date: str

    @model_validator(mode="after")
    def valid_clock(self):
        expected = normalize_context(
            {"reference_time": self.reference_time, "timezone": self.timezone}
        )
        if (
            self.local_datetime != expected["local_datetime"]
            or self.reference_date != expected["reference_date"]
        ):
            raise ValueError("clock echo mismatch")
        return self


class TimeRange(StrictModel):
    start: str | None
    end: str | None
    field: Literal["data_coverage"] = "data_coverage"
    relation: Literal["overlaps"] = "overlaps"
    endpoints: Literal["inclusive"] = "inclusive"


class _ValueGroup(StrictModel):
    """One dataset-level value group (conditions-v1).

    include: the dataset must have any one (mode=any) or every (mode=all)
    value. exclude: the dataset must have none of them. Values may be met
    by different resources of the same dataset.
    """

    mode: Literal["any", "all"] = "any"

    @model_validator(mode="before")
    @classmethod
    def canonical_mode(cls, value: object):
        # "all" over at most one value means the same as "any". Anything
        # else, including a malformed include, is left for field validation.
        if (
            isinstance(value, dict)
            and value.get("mode") == "all"
            and isinstance(value.get("include"), list)
            and len(value["include"]) <= 1
        ):
            value = {**value, "mode": "any"}
        return value


class FormatCondition(_ValueGroup):
    """Formats named by a resource's declared format, file extension or
    profiled content."""

    include: list[FormatName] = Field(
        default_factory=list, max_length=MAX_GROUP_VALUES
    )
    exclude: list[FormatName] = Field(
        default_factory=list, max_length=MAX_GROUP_VALUES
    )

    @model_validator(mode="after")
    def supported(self):
        validate_conditions({"formats": self.model_dump()})
        return self


# Canonical literal: lowercase ASCII parts without the leading dot.
EXTENSION_PATTERN = r"^[a-z0-9]{1,16}(?:\.[a-z0-9]{1,16}){0,2}$"
ExtensionName = Annotated[
    str, Field(max_length=MAX_EXTENSION_CHARS, pattern=EXTENSION_PATTERN)
]


class ExtensionCondition(_ValueGroup):
    """Literal file-name extensions, matched exactly, e.g. "csv.gz"."""

    include: list[ExtensionName] = Field(
        default_factory=list, max_length=MAX_GROUP_VALUES
    )
    exclude: list[ExtensionName] = Field(
        default_factory=list, max_length=MAX_GROUP_VALUES
    )

    @model_validator(mode="after")
    def supported(self):
        validate_conditions({"extensions": self.model_dump()})
        return self


CatalogLabel = Annotated[
    str, Field(min_length=1, max_length=MAX_CATALOG_LABEL)
]


class CatalogCondition(StrictModel):
    """Alternatives and exclusions over one exact catalog field."""

    mode: Literal["any"] = "any"
    include: list[CatalogLabel] = Field(
        default_factory=list, max_length=MAX_GROUP_VALUES
    )
    exclude: list[CatalogLabel] = Field(
        default_factory=list, max_length=MAX_GROUP_VALUES
    )

    @model_validator(mode="after")
    def supported(self):
        checked_catalog_group(self.model_dump())
        return self


def selected_labels(
    group: CatalogCondition | Mapping[str, Sequence[str]] | None,
) -> list[str]:
    """Return labels in the order used by compact facet references."""
    if isinstance(group, CatalogCondition):
        group = dict(group)
    if not group:
        return []
    return [*group.get("include", ()), *group.get("exclude", ())]


@with_choices(CatalogCondition | None, OMITTED)
class CatalogConditions(StrictModel):
    @model_validator(mode="after")
    def bounded_catalog_groups(self):
        # Leave room for overview and turn metadata in the Redis reservation.
        if (
            sum(
                len(group.model_dump_json().encode())
                for field in CATALOG_FIELDS
                if (group := getattr(self, field)) is not None
            )
            > 3500
        ):
            raise ValueError("catalog conditions exceed their storage bound")
        return self


class Conditions(CatalogConditions):
    time: TimeRange | None = None
    place: Annotated[str, Field(pattern=PLACE_KEY)] | None = None
    formats: FormatCondition | None = None
    extensions: ExtensionCondition | None = None

    @model_validator(mode="after")
    def supported_conditions(self):
        value = {}
        if self.time is not None:
            value["time"] = self.time.model_dump(include={"start", "end"})
        if self.place is not None and not is_area_preference(self.place):
            value["place"] = self.place
        for name in ("formats", "extensions", *CATALOG_FIELDS):
            if getattr(self, name) is not None:
                value[name] = getattr(self, name).model_dump()
        validate_conditions(value)
        return self


class RetrievalText(StrictModel):
    """Validated primary and alternate text for retrieval and ranking."""

    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    # From PlannedSearch.added_words. The saved subject doesn't have them.
    search_words: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_QUERY_CHARS,
        exclude_if=lambda value: value is None,
    )

    def expanded(self):
        """Build the actual retrieval text once, even after a restore."""
        if not self.search_words:
            return self
        return RetrievalText.model_validate(
            {
                **self.model_dump(exclude={"search_words"}),
                "query": f"{self.query} {self.search_words}",
            }
        )

    # The query in Chinese, when the query itself is not written in
    # Chinese: it also retrieves candidates and ranks Chinese metadata.
    query_zh: str | None = Field(
        default=None, min_length=1, max_length=MAX_QUERY_CHARS
    )
    # English forms of a Chinese query, its translation first: each also
    # retrieves candidates, and the translation ranks other metadata.
    query_en: list[
        Annotated[str, Field(min_length=1, max_length=MAX_QUERY_CHARS)]
    ] = Field(default_factory=list, max_length=MAX_ALTERNATES)

    @field_validator("query", "query_zh", "search_words")
    @classmethod
    def valid_query(cls, value: str | None):
        try:
            if value is not None:
                normalize_query(value)
        except UnsafeQueryError:
            raise ValueError("invalid search query") from None
        return value

    @field_validator("query_en")
    @classmethod
    def valid_forms(cls, value: list[str]):
        for form in value:
            cls.valid_query(form)
        return value


class RetrievalRequest(RetrievalText):
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_TOP_K)
    conditions: Conditions = Field(default_factory=Conditions)

    @field_validator("conditions")
    @classmethod
    def executable_place(cls, conditions: Conditions):
        if is_area_preference(conditions.place):
            raise ValueError("place preferences are for display")
        return conditions


class ConditionCounts(StrictModel):
    match: int = Field(default=0, ge=0, le=MAX_TOP_K)
    unknown: int = Field(default=0, ge=0, le=MAX_TOP_K)
    outside: int = Field(default=0, ge=0, le=MAX_TOP_K)
    not_checked: int = Field(default=0, ge=0, le=MAX_TOP_K)


class TemporalCoverage(StrictModel):
    start: str | None = Field(max_length=128)
    end: str | None = Field(max_length=128)
    status: Literal["complete", "partial", "absent", "invalid"]
    # title: no declared date, so the period the title names was used.
    source: Literal["metadata", "title"] = "metadata"

    @model_validator(mode="after")
    def valid_coverage(self):
        validate_temporal_coverage(self.model_dump())
        return self


class CsvLayout(StrictModel):
    encoding: Literal[
        "utf-8",
        "utf-8-sig",
        "utf-16",
        "utf-16-le",
        "utf-16-be",
        "cp950",
        "utf-32",
    ]
    separator: Literal[",", ";", "\t"] | None
    header_line: int = Field(ge=1, le=MAX_HEADER_LINE)
    column_count: int = Field(ge=1, le=MAX_CSV_COLUMNS)
    certain: bool
    positions: list[Annotated[int, Field(ge=1, le=MAX_CSV_COLUMNS)]] = Field(
        min_length=1, max_length=MAX_COLUMNS
    )


class ResourceContext(StrictModel):
    resource_id: str = Field(min_length=36, max_length=36)
    name: str = Field(max_length=MAX_RESOURCE_NAME_CHARS)
    format: Literal["CSV", "PDF"]
    url: str = Field(max_length=MAX_URL_CHARS)
    columns: list[str] = Field(max_length=MAX_COLUMNS)
    excerpt: str = Field(max_length=MAX_EXCERPT_CHARS)
    csv_layout: CsvLayout | None = OMITTED
    one_row: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_ROW_CHARS,
        exclude_if=lambda value: value is None,
    )
    matching_columns: list[Annotated[int, Field(ge=0)]] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_MATCHING_COLUMNS,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def valid_matches(self):
        indices = self.matching_columns
        if indices and (
            self.format != "CSV"
            or indices != sorted(set(indices))
            or indices[-1] >= len(self.columns)
        ):
            raise ValueError("invalid matching columns")
        return self


# Applied conditions a card is labelled for.
ConditionPart = Literal["match", "unknown"]
CardConditionStatus = Literal["match", "unknown", "not_checked"]
ConditionName = Literal["time", "place", "formats", "extensions", CatalogField]


AlternativeLabels = Annotated[
    list[CatalogLabel], Field(min_length=1, max_length=MAX_FACET_OPTIONS)
]


class FacetOption(StrictModel):
    value: CatalogLabel
    count: int = Field(ge=0, le=MAX_TOP_K)

    @field_validator("value")
    @classmethod
    def valid_label(cls, value: str):
        if not catalog_label(value):
            raise ValueError("invalid catalog label")
        return value


def _expand_selected_option(option: object, labels: Sequence[str]):
    if not isinstance(option, dict) or set(option) != {"selected", "count"}:
        return option
    index = option["selected"]
    if type(index) is not int or not 0 <= index < len(labels):
        raise ValueError("invalid selected facet reference")
    return {"value": labels[index], "count": option["count"]}


def checked_resource_url(value: str, message: str):
    """Validate the canonical landing URL with the caller's error wording."""
    dataset, _, resource = value.rpartition("/resource/")
    if not dataset or resource_url(dataset, resource) != value:
        raise ValueError(message)
    return value


class ResourceLink(StrictModel):
    name: str = Field(min_length=1, max_length=MAX_RESOURCE_NAME_CHARS)
    format: str = Field(max_length=40)
    url: str = Field(max_length=MAX_URL_CHARS)

    @field_validator("url")
    @classmethod
    def canonical_url(cls, value: str):
        return checked_resource_url(value, "invalid resource landing URL")


class NamedLicence(StrictModel):
    """A licence with a name in CHOICES."""

    id: CatalogLabel


class OwnLicence(StrictModel):
    """Any other licence, in the words that the source gives."""

    text: CatalogLabel


class CardNote(StrictModel):
    """What CHOICES says on a card about one of its values."""

    condition: CatalogField
    value: CatalogLabel
    # The page of the publisher, if the visitor can ask there.
    url: str | None = Field(
        default=None,
        max_length=MAX_URL_CHARS,
        exclude_if=lambda value: value is None,
    )

    @field_validator("url")
    @classmethod
    def page_of_a_publisher(cls, value: str | None):
        if value is not None and not is_publisher_url(value):
            raise ValueError("invalid publisher URL")
        return value


CitationText = Annotated[
    str, Field(min_length=1, max_length=MAX_CITATION_TEXT)
]
CitationDOI = Annotated[
    str, Field(max_length=MAX_CITATION_DOI, pattern="^" + DOI_TEXT + "$")
]


class Citation(StrictModel):
    author: CitationText | None = OMITTED
    version: CitationText | None = OMITTED
    doi: CitationDOI | None = OMITTED


PlaceRelation = Literal["town", "nearby", "county_only", "unknown", "outside"]


FormatCode = Annotated[str, Field(pattern=r"^[A-Z0-9]{1,12}$")]


class FormatMatch(StrictModel):
    name: str = Field(max_length=MAX_RESOURCE_NAME_CHARS)
    reason: Literal["archive", "conflict", "read"]
    format: FormatCode
    declared: FormatCode | None = OMITTED

    @model_validator(mode="after")
    def signs(self):
        if self.reason == "read":
            if self.declared is None and self.format in ("CSV", "PDF"):
                return self
        elif self.declared and self.declared != self.format:
            return self
        raise ValueError("invalid format match")


class Card(StrictModel):
    rank: int
    dataset_id: str
    title: str
    url: str
    snippet: str
    snippet_truncated: Literal[True] | None = OMITTED
    organization_title: str
    citation: Citation | None = OMITTED
    # The id of the publisher in CKAN. Unlike its title, it never changes.
    # The website removes it before it answers the browser.
    organization_id: str | None = Field(
        default=None, max_length=512, exclude_if=lambda value: not value
    )
    licence: NamedLicence | OwnLicence | None
    file_count: int = Field(ge=0, le=100_000)
    file_access: Literal["available", "on_request", "none"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    resource_formats: list[str]
    format_match: FormatMatch | None = OMITTED
    metadata_modified: str
    temporal_coverage: TemporalCoverage
    time_relation: Literal["covers", "inside", "partial"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    place_relation: PlaceRelation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # Empty means a mapped extent with no Taiwanese county names.
    coverage_counties: (
        list[Annotated[str, Field(pattern=r"^[0-9]{5}$")]] | None
    ) = Field(
        default=None,
        max_length=22,
        exclude_if=lambda value: value is None,
    )
    # Where we read the location, if the publisher didn't give it.
    coverage_source: Literal["files", "text"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    notes: list[CardNote] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    presentation: dict | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    language: list[CatalogLabel] = Field(
        default_factory=list,
        max_length=MAX_CARD_LANGUAGES,
        exclude_if=lambda value: not value,
    )
    inferred_language: InferredLanguage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    resource_context: list[ResourceContext] = Field(max_length=MAX_RESOURCES)
    matched_resources: list[ResourceLink] = Field(
        default_factory=list,
        max_length=MAX_MATCHED_RESOURCES,
        exclude_if=lambda value: not value,
    )
    condition_status: CardConditionStatus
    # Per applied condition; outside results never reach a card.
    condition_parts: dict[ConditionName, ConditionPart] = Field(
        default_factory=dict
    )

    @field_validator("presentation", mode="before")
    @classmethod
    def valid_presentation(cls, value: object):
        return validate_card_presentation(value) if value is not None else None

    @field_validator("licence", mode="before")
    @classmethod
    def valid_licence(cls, value: object):
        return validate_card_licence(value)

    @field_validator("language")
    @classmethod
    def valid_published_languages(cls, value: list[str]):
        return validate_published_languages(value)

    @field_validator("resource_context")
    @classmethod
    def valid_resource_context(cls, value: list[ResourceContext]):
        # Only the card may add indices to the sealed catalog context.
        card_resources(
            [item.model_dump(exclude={"matching_columns"}) for item in value]
        )
        return value

    @model_validator(mode="after")
    def parts_agree_with_status(self):
        if self.time_relation and (
            self.condition_parts.get("time") != "match"
            or self.temporal_coverage.status != "complete"
            or self.temporal_coverage.source == "title"
        ):
            raise ValueError("invalid time relation")
        if self.condition_parts and (
            self.condition_status == "not_checked"
            or combine(self.condition_parts.values()) != self.condition_status
        ):
            raise ValueError("condition parts disagree with status")
        return self

    @model_validator(mode="after")
    def resource_context_belongs_to_dataset(self):
        if any(
            entry.url != self.url + "/resource/" + entry.resource_id
            for entry in self.resource_context
        ):
            raise ValueError("resource context dataset mismatch")
        if any(
            entry.url.rpartition("/resource/")[0] != self.url
            for entry in self.matched_resources
        ):
            raise ValueError("matched resource dataset mismatch")
        return self


ConditionGroup = Literal[
    "time",
    "place",
    "formats_include",
    "formats_exclude",
    "extensions_include",
    "extensions_exclude",
    CatalogGroup,
]


DatasetId = Annotated[str, Field(pattern=rf"^{UUID_PATTERN}$")]


class PublicFilterExample(StrictModel):
    """A dataset outside one filter, with the same facts as a card."""

    model_config = ConfigDict(
        extra="ignore", json_schema_extra={"additionalProperties": False}
    )

    title: str = Field(min_length=1, max_length=512)
    url: str = Field(max_length=4096)
    resource_formats: list[Annotated[str, Field(max_length=1024)]] = Field(
        max_length=256
    )
    temporal_coverage: TemporalCoverage
    licence: NamedLicence | OwnLicence | None
    values: list[CatalogLabel] | None = OMITTED
    coverage_counties: list[str] | None = OMITTED
    language: list[CatalogLabel] | None = OMITTED
    inferred_language: InferredLanguage | None = OMITTED


MAX_SUGGESTIONS = 4


class FilterExample(PublicFilterExample):
    model_config = ConfigDict(extra="forbid")
    dataset_id: DatasetId


class _Suggestion(StrictModel):
    group: ConditionGroup | Literal["all"]
    count: int = Field(ge=1, le=MAX_DOCUMENTS)


class PublicFilterSuggestion(_Suggestion):
    example: PublicFilterExample | None = OMITTED


class FilterSuggestion(_Suggestion):
    example: FilterExample | None = OMITTED


class RemovalCounts(StrictModel):
    manifest_sha256: str
    suggestions: list[FilterSuggestion] = Field(max_length=MAX_SUGGESTIONS)


SearchStatus = Literal["ok", "unavailable"]
Ranking = Literal[
    "opensearch-haystack-rrf", "nvidia-rerank", "catalog-selection"
]
RerankStatus = Literal["disabled", "not_run", "applied", "fallback"]
FilterScope = Literal["none", "index_prefilter", "catalog_selection"]


class RetrievalResponse(StrictModel):
    api_version: Literal["1"] = "1"
    request_id: str
    revision: str
    catalog_manifest_sha256: str
    mode: Literal["ai"] = "ai"
    status: SearchStatus
    decision: Literal["search"] = "search"
    cards: list[Card]
    ranking: Ranking
    rerank_status: RerankStatus
    candidate_count: int = Field(ge=0, le=MAX_TOP_K)
    warnings: list[str]
    timing_ms: dict[str, float]
    context_used: ContextUsed | None
    parsed_conditions: Conditions
    applied_conditions: Conditions | None
    facets: dict[
        CatalogField,
        Annotated[list[FacetOption], Field(max_length=MAX_FACET_OPTIONS)],
    ] = Field(default_factory=dict, exclude_if=lambda value: not value)
    alternatives: dict[CatalogField, AlternativeLabels] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    filter_suggestions: list[FilterSuggestion] | None = Field(
        default=None,
        max_length=MAX_SUGGESTIONS,
        exclude_if=lambda value: value is None,
    )
    filter_scope: FilterScope
    condition_counts: ConditionCounts
    more_relevant: bool | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The first cards are the relevant ones, so take cards[:relevant_count].
    # The page shows the others only after a click. The very first may qualify
    # by catalog evidence. None without scores: then the page shows them all.
    relevant_count: int | None = Field(ge=0, le=MAX_TOP_K)
    # Reranker score of each card, in card order; null when the reranker
    # reported none. Only the website trace keeps them.
    rerank_scores: (
        list[Annotated[float, Field(allow_inf_nan=False)]] | None
    ) = Field(default=None, max_length=MAX_TOP_K)
    # Check the full-pool cutoff before serialization.
    rerank_relevance_cutoff: (
        Annotated[
            float, Field(ge=CALIBRATED_RELEVANCE_FLOOR, allow_inf_nan=False)
        ]
        | None
    ) = Field(default=None, exclude=True, repr=False)
    # Private HTTP header metadata lives outside the JSON schemas.
    _rerank_replay: dict | None = PrivateAttr(default=None)
    _pinned_first: str | None = PrivateAttr(default=None)

    # Remove after 2027-03-31: older retrieval replies used a draft label.
    @field_validator("api_version", mode="before")
    @classmethod
    def read_draft_version(cls, value: object):
        return "1" if value == "1-draft" else value

    @field_validator("facets", mode="before")
    @classmethod
    def expand_selected_facets(cls, value: object, info: ValidationInfo):
        if not isinstance(value, dict):
            return value
        applied = info.data.get("applied_conditions")
        expanded = {}
        for name, options in value.items():
            if name not in CATALOG_FIELDS or not isinstance(options, list):
                expanded[name] = options
                continue
            labels = selected_labels(getattr(applied, name, None))
            expanded[name] = [
                _expand_selected_option(option, labels) for option in options
            ]
        return expanded

    @model_validator(mode="after")
    def facets_count_returned_cards(self):
        for name, options in self.facets.items():
            selected = set(
                selected_labels(getattr(self.applied_conditions, name, None))
            )
            if len({option.value for option in options}) != len(
                options
            ) or any(
                option.count > len(self.cards)
                or (option.count == 0 and option.value not in selected)
                for option in options
            ):
                raise ValueError("invalid catalog facet counts")
        return self

    @model_validator(mode="after")
    def distinct_alternatives(self):
        for name, labels in self.alternatives.items():
            selected = set(
                selected_labels(getattr(self.applied_conditions, name, None))
            )
            options = self.facets.get(name, [])
            used = selected | {option.value for option in options}
            if (
                len(options) + len(labels) > MAX_FACET_OPTIONS
                or len(set(labels)) != len(labels)
                or not used.isdisjoint(labels)
                or not all(map(catalog_label, labels))
            ):
                raise ValueError("invalid catalog alternatives")
        return self

    @model_validator(mode="after")
    def relevance_needs_applied_scores(self):
        if self.relevant_count is not None and (
            self.rerank_status != "applied"
            or self.relevant_count > len(self.cards)
        ):
            raise ValueError("relevant count disagrees with ranking")
        scores = self.rerank_scores
        cutoff = self.rerank_relevance_cutoff
        if cutoff is not None and scores is None:
            raise ValueError("rerank cutoff requires scores")
        if scores is not None and (
            len(scores) != len(self.cards)
            or not valid_relevance_prefix(scores, self.relevant_count, cutoff)
        ):
            raise ValueError("rerank scores disagree with ranking")
        return self

    @model_validator(mode="after")
    def card_parts_name_applied_conditions(self):
        # Every card is labelled for exactly the conditions that ran.
        applied = self.applied_conditions
        fields = (
            set()
            if applied is None
            else {
                name
                for name in get_args(ConditionName)
                if getattr(applied, name) is not None
                and (name != "place" or not is_area_preference(applied.place))
            }
        )
        for card in self.cards:
            checked = card.condition_status != "not_checked"
            if checked != bool(fields) or set(card.condition_parts) != fields:
                raise ValueError("card condition parts mismatch")
            if card.format_match and not (
                applied and applied.formats and applied.formats.include
            ):
                raise ValueError("format match without a requested format")
        return self

    def reordered(self, order: Sequence[int]):
        """Reorder cards and their scores, numbering cards from one.

        model_copy skips validation. Pass every old index once and keep
        relevant cards ahead of weaker ones.
        """
        cards = [
            self.cards[index].model_copy(update={"rank": rank})
            for rank, index in enumerate(order, 1)
        ]
        scores = self.rerank_scores
        return self.model_copy(
            update={
                "cards": cards,
                "rerank_scores": None
                if scores is None
                else [scores[i] for i in order],
            }
        )
