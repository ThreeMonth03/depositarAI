"""The JSON emitted by the browser-facing website routes."""

# Answer models replace inherited fields with narrower ones.
# pyright: reportIncompatibleVariableOverride=false

from typing import Annotated, Literal

from pydantic import MISSING, BaseModel, ConfigDict, Field

from depositarai.api.conversation.wire.agent_settings import AgentTitle, Name
from depositarai.api.conversation.wire.notice_codes import PublicNotice
from depositarai.api.conversation.wire.public_replies import (
    MAX_OVERVIEW_SENTENCE_CHARS,
    MAX_OVERVIEW_SENTENCES,
    OverviewLanguage,
    SourceField,
)
from depositarai.api.conversation.wire.turn_replies import (
    MAX_CITATIONS,
    MAX_QUOTE_CHARS,
    MAX_QUOTES,
    AgentAnswer,
    ResultNote,
    SearchWords,
    SitePart,
)
from depositarai.api.conversation.wire.types import MAX_SAVED_SEARCHES
from depositarai.api.retrieval.card_fields import (
    MAX_FILENAME_YEAR,
    MAX_FILENAME_YEARS,
    MAX_FILES_IN_SUMMARY,
    MAX_MISSING_LINKS,
    MAX_MISSING_NAME_CHARS,
    MAX_SUMMARY_CHARS,
    MIN_FILENAME_YEAR,
)
from depositarai.api.retrieval.schemas import (
    MAX_SUGGESTIONS,
    AlternativeLabels,
    CardConditionStatus,
    CatalogLabel,
    CitationDOI,
    CitationText,
    ConditionPart,
    CsvLayout,
    FormatMatch,
    PlaceRelation,
    PublicFilterSuggestion,
)
from depositarai.api.shared.catalog_limits import (
    MAX_CARD_LANGUAGES,
    MAX_MATCHED_RESOURCES,
    MAX_MATCHING_COLUMNS,
)
from depositarai.api.shared.schemas import with_choices
from depositarai.api.shared.stages import MAX_SENTENCE_SOURCES
from depositarai.catalog.choices import CatalogField
from depositarai.catalog.policy import SHA256_RE
from depositarai.catalog.query import MAX_TOP_K
from depositarai.catalog.resources import (
    MAX_COLUMN_CHARS,
    MAX_COLUMNS,
    MAX_EXCERPT_CHARS,
    MAX_RESOURCE_NAME_CHARS,
    MAX_RESOURCES,
    MAX_ROW_CHARS,
    MAX_URL_CHARS,
)
from depositarai.ckan_ids import UUID_PATTERN
from depositarai.conditions.predicates import MAX_GROUP_VALUES
from depositarai.conditions.query import PLACE_KEY
from depositarai.trace.contract import (
    CaptureStatus,
    ConsentVersion,
    DeletionStatus,
)

from .session_limits import (
    MAX_EXTENSIONS,
    MAX_QUESTIONS,
)


class PublicModel(BaseModel):
    # The input can be a private or older stored reply. The output is closed.
    model_config = ConfigDict(
        extra="ignore",
        strict=True,
        allow_inf_nan=False,
        json_schema_extra={"additionalProperties": False},
    )


Hex32 = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Hex64 = Annotated[str, Field(pattern=SHA256_RE.pattern)]
Date = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
Place = Annotated[str, Field(pattern=PLACE_KEY)]
Provider = Annotated[str, Field(min_length=1)]
PublicWarning = Literal[
    "condition_filter_unavailable",
    "unknown_condition_results_retained",
    "file_browse_verification_unavailable",
    "rerank_fallback",
    "vector_recall_unavailable",
]

# The entry in front of the website adds codes of its own.
ErrorCode = Literal[
    "attempt_capacity",
    "attempt_failed",
    "authentication_required",
    "body_limit",
    "busy",
    "capture_unavailable",
    "host_denied",
    "invalid_condition_edit",
    "invalid_condition_id",
    "invalid_request",
    "invalid_search_anyway",
    "invalid_timezone",
    "invisible_characters",
    "json_required",
    "length_required",
    "method_not_allowed",
    "not_found",
    "origin_denied",
    "overview_unavailable",
    "public_entry_contract_changed",
    "earlier_search_unavailable",
    "request_timeout",
    "session_busy",
    "session_capacity",
    "session_changed",
    "session_expired",
    "session_required",
    "session_store_unavailable",
    "turn_limit",
    "unavailable",
    "upstream_unavailable",
]


class ValueGroup(PublicModel):
    mode: Literal["any", "all"]
    include: list[str] = Field(max_length=MAX_GROUP_VALUES)
    exclude: list[str] = Field(max_length=MAX_GROUP_VALUES)


class CatalogGroup(ValueGroup):
    mode: Literal["any"]
    include: list[CatalogLabel] = Field(max_length=MAX_GROUP_VALUES)
    exclude: list[CatalogLabel] = Field(max_length=MAX_GROUP_VALUES)


@with_choices(CatalogGroup | None, None)
class CatalogGroups(PublicModel):
    pass


class DateRange(PublicModel):
    start: str | None
    end: str | None


class SearchTime(DateRange):
    field: Literal["data_coverage"]
    relation: Literal["overlaps"]
    endpoints: Literal["inclusive"]


class LunarText(PublicModel):
    calendar: Literal["lunar"]
    text: str


class PublicConditionSet(CatalogGroups):
    place: Place | MISSING = MISSING
    time: DateRange | None
    formats: ValueGroup | None
    extensions: ValueGroup | None = None
    unapplied_time: LunarText | None = None


class PublicState(PublicConditionSet):
    topic: str


class PublicConditionChanges(PublicModel):
    added: PublicConditionSet
    removed: PublicConditionSet
    kept: PublicConditionSet


class PublicConditions(CatalogGroups):
    time: SearchTime | None
    place: Place | None
    formats: ValueGroup | None
    extensions: ValueGroup | None = None


class PublicCoverage(DateRange):
    start: Annotated[str, Field(min_length=1, max_length=128)] | None
    end: Annotated[str, Field(min_length=1, max_length=128)] | None
    status: Literal["complete", "partial", "absent", "invalid"]
    source: Literal["metadata", "title"] | MISSING = MISSING


class PublicResourceLink(PublicModel):
    name: str = Field(max_length=MAX_RESOURCE_NAME_CHARS)
    format: str = Field(max_length=40)
    url: str = Field(max_length=MAX_URL_CHARS)


class PublicFileQuote(PublicModel):
    dataset_id: str
    dataset_title: str
    file: PublicResourceLink
    text: str = Field(max_length=MAX_QUOTE_CHARS)


class PublicResourceContext(PublicResourceLink):
    resource_id: Annotated[str, Field(pattern=rf"^{UUID_PATTERN}$")]


class CsvResourceContext(PublicResourceContext):
    format: Literal["CSV"]
    columns: list[
        Annotated[str, Field(max_length=MAX_COLUMN_CHARS, pattern=r"\S")]
    ] = Field(min_length=1, max_length=MAX_COLUMNS)
    excerpt: Literal[""]
    csv_layout: CsvLayout | MISSING = MISSING
    one_row: (
        Annotated[str, Field(max_length=MAX_ROW_CHARS, pattern=r"\S")]
        | MISSING
    ) = MISSING
    matching_columns: (
        Annotated[
            list[Annotated[int, Field(ge=0, le=MAX_COLUMNS - 1)]],
            Field(min_length=1, max_length=MAX_MATCHING_COLUMNS),
        ]
        | MISSING
    ) = MISSING


class PdfResourceContext(PublicResourceContext):
    format: Literal["PDF"]
    columns: list[str] = Field(max_length=0)
    excerpt: str = Field(max_length=MAX_EXCERPT_CHARS, pattern=r"\S")


class PublicCardSummary(PublicModel):
    source: Literal[
        "remarks", "process_step", "resource_description", "archived_extract"
    ]
    text: str = Field(min_length=1, max_length=MAX_SUMMARY_CHARS)


class PublicFileDescription(PublicModel):
    name: str = Field(min_length=1, max_length=MAX_RESOURCE_NAME_CHARS)
    text: str = Field(min_length=1, max_length=MAX_SUMMARY_CHARS)


class PublicCardPresentation(PublicModel):
    summary: PublicCardSummary | MISSING = MISSING
    file_descriptions: (
        Annotated[
            list[PublicFileDescription],
            Field(min_length=1, max_length=MAX_FILES_IN_SUMMARY),
        ]
        | MISSING
    ) = MISSING
    # The names of up to two files, if there is no other text.
    file_names: (
        Annotated[
            list[
                Annotated[
                    str,
                    Field(min_length=1, max_length=MAX_RESOURCE_NAME_CHARS),
                ]
            ],
            Field(min_length=1, max_length=MAX_FILES_IN_SUMMARY),
        ]
        | MISSING
    ) = MISSING
    filename_years: (
        Annotated[
            list[
                Annotated[
                    int, Field(ge=MIN_FILENAME_YEAR, le=MAX_FILENAME_YEAR)
                ]
            ],
            Field(max_length=MAX_FILENAME_YEARS),
        ]
        | MISSING
    ) = MISSING
    missing_links: (
        Annotated[
            list[Annotated[str, Field(max_length=MAX_MISSING_NAME_CHARS)]],
            Field(max_length=MAX_MISSING_LINKS),
        ]
        | MISSING
    ) = MISSING
    duplicate_key: Hex64 | MISSING = MISSING
    process_step: (
        Annotated[str, Field(min_length=1, max_length=MAX_SUMMARY_CHARS)]
        | MISSING
    ) = MISSING


@with_choices(ConditionPart | MISSING, MISSING)
class PublicConditionParts(PublicModel):
    place: ConditionPart | MISSING = MISSING
    time: ConditionPart | MISSING = MISSING
    formats: ConditionPart | MISSING = MISSING
    extensions: ConditionPart | MISSING = MISSING


class PublicNamedLicence(PublicModel):
    id: CatalogLabel


class PublicOwnLicence(PublicModel):
    text: CatalogLabel


class PublicCardNote(PublicModel):
    condition: CatalogField
    value: CatalogLabel
    url: Annotated[str, Field(max_length=MAX_URL_CHARS)] | MISSING = MISSING


class PublicCitation(PublicModel):
    author: CitationText | MISSING = MISSING
    version: CitationText | MISSING = MISSING
    doi: CitationDOI | MISSING = MISSING


class PublicCard(PublicModel):
    rank: int | MISSING = MISSING
    dataset_id: str
    title: str
    url: str
    snippet: str
    organization_title: str
    # Null if none is given. A reply stored by an older site has neither field.
    licence: PublicNamedLicence | PublicOwnLicence | None | MISSING = MISSING
    file_count: Annotated[int, Field(ge=0)] | MISSING = MISSING
    resource_formats: list[str]
    format_match: FormatMatch | MISSING = MISSING
    metadata_modified: str | MISSING = MISSING
    temporal_coverage: PublicCoverage
    coverage_counties: (
        Annotated[
            list[Annotated[str, Field(pattern=r"^[0-9]{5}$")]],
            Field(max_length=22),
        ]
        | MISSING
    ) = MISSING
    coverage_source: Literal["files", "text"] | MISSING = MISSING
    place_relation: PlaceRelation | MISSING = MISSING
    notes: list[PublicCardNote] | MISSING = MISSING
    presentation: PublicCardPresentation | MISSING = MISSING
    language: (
        Annotated[list[CatalogLabel], Field(max_length=MAX_CARD_LANGUAGES)]
        | MISSING
    ) = MISSING
    inferred_language: Literal["zho", "eng"] | MISSING = MISSING
    matched_resources: (
        Annotated[
            list[PublicResourceLink], Field(max_length=MAX_MATCHED_RESOURCES)
        ]
        | MISSING
    ) = MISSING
    resource_context: list[CsvResourceContext | PdfResourceContext] = Field(
        max_length=MAX_RESOURCES
    )
    condition_status: CardConditionStatus
    condition_parts: PublicConditionParts
    file_access: Literal["available", "on_request", "none"] | MISSING = MISSING
    time_relation: Literal["covers", "inside", "partial"] | MISSING = MISSING
    citation: PublicCitation | MISSING = MISSING
    snippet_truncated: Literal[True] | MISSING = MISSING


class PublicFacet(PublicModel):
    value: CatalogLabel
    count: int = Field(ge=0, le=MAX_TOP_K)


@with_choices(list[PublicFacet] | MISSING, MISSING)
class PublicFacets(PublicModel):
    pass


@with_choices(AlternativeLabels | MISSING, MISSING)
class PublicAlternatives(PublicModel):
    pass


class PublicConditionCounts(PublicModel):
    match: int = Field(ge=0)
    unknown: int = Field(ge=0)
    outside: int = Field(ge=0)
    not_checked: int = Field(ge=0)


class PublicSearch(PublicModel):
    cards: list[PublicCard] = Field(max_length=MAX_TOP_K)
    facets: PublicFacets | MISSING = MISSING
    alternatives: PublicAlternatives | MISSING = MISSING
    filter_suggestions: list[PublicFilterSuggestion] | MISSING = Field(
        default=MISSING, max_length=MAX_SUGGESTIONS
    )
    warnings: list[PublicWarning]
    parsed_conditions: PublicConditions | MISSING = MISSING
    applied_conditions: PublicConditions | None = None
    condition_counts: PublicConditionCounts | MISSING = MISSING
    more_relevant: bool | MISSING = MISSING
    relevant_count: Annotated[int, Field(ge=0, le=MAX_TOP_K)] | None
    data_version: (
        Annotated[str, Field(pattern=r"^data-[0-9a-f]{24}$")] | MISSING
    ) = MISSING


@with_choices(Hex64 | MISSING, MISSING, ("_include", "_exclude"))
class PublicConditionIds(PublicModel):
    time: Hex64 | MISSING = MISSING
    place: Hex64 | MISSING = MISSING
    formats_include: Hex64 | MISSING = MISSING
    formats_exclude: Hex64 | MISSING = MISSING
    extensions_include: Hex64 | MISSING = MISSING
    extensions_exclude: Hex64 | MISSING = MISSING


class PublicConditionEditor(PublicModel):
    ids: PublicConditionIds
    formats: list[str]
    max_formats: int = Field(gt=0)
    max_catalog_values: Literal[4] | MISSING = MISSING
    min_year: int = Field(gt=0)
    max_year: int = Field(gt=0)


class PublicVersionResource(PublicModel):
    name: str
    date: Date
    url: str


class PublicTiming(PublicModel):
    total: float | MISSING = MISSING


class PublicTurnResult(PublicModel):
    status: Literal[
        "ok", "rejected", "clarification_required", "unavailable", "degraded"
    ]
    message: PublicNotice
    # Beside an off_topic message, which a page that lacks this field shows.
    about_site: SitePart | MISSING = MISSING
    catalog_count: Literal[True] | MISSING = MISSING
    count_version: Annotated[int, Field(ge=1, le=MAX_QUESTIONS)] | MISSING = (
        MISSING
    )
    state: PublicState
    changes: PublicConditionChanges | MISSING = MISSING
    search: PublicSearch | None
    search_words: SearchWords | MISSING = MISSING
    timing_ms: PublicTiming
    notices: list[PublicNotice] | MISSING = MISSING
    result_note: ResultNote | MISSING = MISSING
    followup_notice: PublicNotice | MISSING = MISSING
    catalog_sources: (
        Annotated[list[PublicResourceLink], Field(max_length=MAX_CITATIONS)]
        | MISSING
    ) = MISSING
    quotes: (
        Annotated[list[PublicFileQuote], Field(max_length=MAX_QUOTES)]
        | MISSING
    ) = MISSING
    answer: AgentAnswer | MISSING = MISSING
    version_resource: PublicVersionResource | MISSING = MISSING
    comparison_visible_count: (
        Annotated[int, Field(ge=1, le=MAX_TOP_K)] | MISSING
    ) = MISSING
    search_anyway: Hex64 | MISSING = MISSING
    earlier_search_version: (
        Annotated[int, Field(ge=1, le=MAX_QUESTIONS)] | MISSING
    ) = MISSING


class PublicTraceMetadata(PublicModel):
    consent_version: ConsentVersion | Literal["search-trace-v2"]
    retention_days: float = Field(gt=0)


class PublicSiteName(PublicModel):
    zh: str
    en: str


class PublicSite(PublicModel):
    address: str = Field(pattern=r"^https://")
    name: PublicSiteName
    title: str | MISSING = MISSING


class PublicOperator(PublicModel):
    name: str = Field(min_length=1)
    email: str = Field(min_length=1)


class PublicMonitoring(PublicModel):
    """What the monitoring release writes for the page."""

    questions_days: int = Field(ge=1)
    access_days: int = Field(ge=1)
    metrics_days: int = Field(ge=1)
    countries: bool


class PublicRecords(PublicModel):
    raw_questions: bool
    addresses: bool
    # None: this site has no monitoring. Missing: the website doesn't know.
    monitoring: PublicMonitoring | None | MISSING = MISSING


class PublicServices(PublicModel):
    """The name of the service outside that answers for each model.

    None: the model runs on the site's own machines.
    """

    answer: Provider | None
    scope: Provider | None
    # Missing: the answer model also writes the summary.
    summary: Provider | None | MISSING = MISSING


class PublicFeatures(PublicModel):
    """What a site can do without, and whether this one has it."""

    ai_summary: bool
    literal_search: Literal[True] | MISSING = MISSING
    catalog_file: bool
    # The human check, the cookies and the limits for each visitor.
    public_entry: bool
    # Visitors can agree that a search is recorded in full.
    sharing: bool


class PublicDataUser(PublicModel):
    """An agent, and who gets data from it outside."""

    title: AgentTitle
    providers: list[Provider]


class PublicTracePolicy(PublicTraceMetadata):
    available: bool
    # A page offers sharing if the version of its own words is here.
    consent_versions: list[ConsentVersion] | MISSING = MISSING
    site: PublicSite | MISSING = MISSING
    operator: PublicOperator | MISSING = MISSING
    records: PublicRecords | MISSING = MISSING
    # Missing: the website doesn't know whether a service outside answers.
    ai_services: PublicServices | MISSING = MISSING
    # Missing: the site has them all.
    features: PublicFeatures | MISSING = MISSING
    # Missing: this site has no agents.
    agents: list[PublicDataUser] | MISSING = MISSING
    # Remove after 2027-01-31: open pages still read it. It is operator.email.
    deletion_contact: str | MISSING = MISSING
    unavailable_reason: (
        Literal["unavailable", "deletion_contact_missing"] | MISSING
    ) = MISSING


class PublicTraceStatus(PublicTraceMetadata):
    enabled: bool
    shared_search_id: Hex32 | None
    capture_status: CaptureStatus
    deletion_status: DeletionStatus


class PublicInteraction(PublicModel):
    answer: Hex32
    cards: list[Hex32] = Field(max_length=MAX_TOP_K)


class PublicContext(PublicModel):
    reference_date: Date
    timezone: str = Field(min_length=1, max_length=64)
    reference_time: str | MISSING = MISSING
    local_datetime: str | MISSING = MISSING


class PublicTurnReply(PublicModel):
    # A reply to a person in distress keeps the version, which starts at 0.
    version: int = Field(ge=0, le=MAX_QUESTIONS)
    interaction: PublicInteraction | None = None
    result: PublicTurnResult
    context_used: PublicContext
    trace: PublicTraceStatus | MISSING = MISSING
    condition_editor: PublicConditionEditor | MISSING = MISSING
    search_versions: (
        Annotated[
            list[Annotated[int, Field(ge=1, le=MAX_QUESTIONS)]],
            Field(min_length=1, max_length=MAX_SAVED_SEARCHES),
        ]
        | MISSING
    ) = MISSING


class PublicOverviewSentence(PublicModel):
    field: SourceField | MISSING = MISSING
    resource_id: (
        Annotated[str, Field(pattern=rf"^{UUID_PATTERN}$")] | MISSING
    ) = MISSING
    text: str = Field(
        min_length=1, max_length=MAX_OVERVIEW_SENTENCE_CHARS, pattern=r"\S"
    )
    sources: list[Annotated[int, Field(ge=1, le=MAX_TOP_K)]] = Field(
        min_length=1, max_length=MAX_SENTENCE_SOURCES
    )


class PublicOverview(PublicModel):
    output_language: OverviewLanguage | MISSING = MISSING
    status: Literal["ok", "none"]
    sentences: list[PublicOverviewSentence] = Field(
        max_length=MAX_OVERVIEW_SENTENCES
    )


class PublicOverviewReply(PublicModel):
    version: int = Field(ge=1, le=MAX_QUESTIONS)
    overview: PublicOverview


class PublicPrincipal(PublicModel):
    kind: Literal["private", "guest"]
    id: Hex64 | None


class PublicAccessLimits(PublicModel):
    turns: Annotated[int, Field(gt=0)] | None
    window_seconds: Annotated[int, Field(gt=0)] | None


class PublicSiteNotice(PublicModel):
    start: str
    end: str
    kind: Literal["scheduled", "degraded"]
    text: str = Field(min_length=1, max_length=120, pattern=r"\S")


class PublicAgent(PublicModel):
    name: Name
    title: AgentTitle


class PublicAccess(PublicModel):
    mode: Literal["private", "anonymous"]
    principal: PublicPrincipal
    access_verified: Literal[True]
    limits: PublicAccessLimits
    trace_policy: PublicTracePolicy | MISSING = MISSING
    site_notice: PublicSiteNotice | MISSING = MISSING
    site: PublicSite | MISSING = MISSING
    agents: list[PublicAgent] | MISSING = MISSING


class PublicSession(PublicModel):
    extensions: Literal[0] | MISSING = MISSING
    token: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    version: Literal[0]
    expires_in: float = Field(gt=0, le=2_147_483)
    max_turns: int = Field(ge=1, le=MAX_QUESTIONS)
    trace: PublicTraceStatus | MISSING = MISSING


class PublicSavedSearch(PublicModel):
    version: int = Field(ge=1, le=MAX_QUESTIONS)
    state: PublicState


class PublicExtension(PublicModel):
    extensions: int = Field(ge=1, le=MAX_EXTENSIONS)
    expires_in: float = Field(gt=0)


class PublicResume(PublicModel):
    extensions: int | MISSING = Field(default=MISSING, ge=0, le=MAX_EXTENSIONS)
    version: int = Field(ge=1, le=MAX_QUESTIONS)
    expires_in: float = Field(gt=0)
    max_turns: int = Field(ge=1, le=MAX_QUESTIONS)
    searches: list[PublicSavedSearch] = Field(max_length=MAX_SAVED_SEARCHES)


class PublicExtensionReply(PublicModel):
    extension: PublicExtension


class PublicSessionStatus(PublicModel):
    resume: PublicResume | MISSING = MISSING
    status: Literal["failed", "cleared"] | MISSING = MISSING
    trace: PublicTraceStatus | None


class PublicCommittedTurn(PublicModel):
    status: Literal["committed"]
    version: int = Field(ge=1, le=MAX_QUESTIONS)


class PublicErrorCode(PublicModel):
    code: ErrorCode


class PublicProblem(PublicModel):
    error: PublicErrorCode
    trace: PublicTraceStatus | MISSING = MISSING


class PublicHealth(PublicModel):
    status: Literal["ok"]
