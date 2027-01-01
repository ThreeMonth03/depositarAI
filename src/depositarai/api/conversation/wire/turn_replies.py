"""Define validated conversation turn replies for the API and browser."""

from collections.abc import Iterable, Mapping
from typing import Annotated, Any, Literal

from pydantic import (
    AliasChoices,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

from depositarai.api.retrieval.card_fields import (
    MAX_TURN_CITATION_BYTES,
    MAX_TURN_LANGUAGE_BYTES,
    MAX_TURN_PRESENTATION_BYTES,
    card_citation_bytes,
    card_presentation_bytes,
    published_language_bytes,
    separate_copies,
)
from depositarai.api.retrieval.schemas import (
    MAX_SHORT_LIST_SUGGESTIONS,
    SHORT_LIST,
    Card,
    Conditions,
    ResourceLink,
    RetrievalResponse,
    RetrievalText,
    checked_resource_url,
)
from depositarai.api.shared.schemas import OMITTED, StrictModel
from depositarai.catalog.query import (
    MAX_ALTERNATES,
    MAX_QUERY_CHARS,
    MAX_TOP_K,
)
from depositarai.catalog.resources import (
    MAX_COLUMN_TOTAL_CHARS,
    MAX_COLUMNS,
    MAX_RESOURCE_NAME_CHARS,
    MAX_URL_CHARS,
)
from depositarai.conditions.query import is_area_preference
from depositarai.extension import List, Table, Text

from .agent_settings import AgentTitle, Name
from .condition_edits import removable_conditions
from .notice_codes import NoticeDetails, NoticeString, notice_details
from .turn_plan import CatalogTurnPlan, CommittedPlan
from .types import ConditionChanges, CountSelection, DatasetId, SearchState


class VersionResource(StrictModel):
    name: str = Field(min_length=1, max_length=MAX_RESOURCE_NAME_CHARS)
    date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    url: str = Field(max_length=MAX_URL_CHARS)

    @field_validator("url")
    @classmethod
    def canonical_url(cls, value: str):
        return checked_resource_url(value, "invalid version resource URL")


MAX_CITATIONS = 8
MAX_DISPLAYS = 4
MAX_NOTICES = 4
MAX_QUOTES = 3
MAX_QUOTE_CHARS = MAX_COLUMN_TOTAL_CHARS + MAX_COLUMNS


class FileQuote(StrictModel):
    """A passage from a file, word for word, or the names of its columns."""

    dataset_id: DatasetId
    dataset_title: str = Field(max_length=250)
    file: ResourceLink
    text: str = Field(min_length=1, max_length=MAX_QUOTE_CHARS)


class AgentAnswer(StrictModel):
    """The agent that wrote the message, and the results of its tools."""

    agent: Name
    title: AgentTitle
    displays: list[Text | Table | List] = Field(max_length=MAX_DISPLAYS)


# Why a reply has no search, or a limited one.
Reason = Literal[
    "none",
    "off_topic",
    "unsafe",
    "distress",
    "missing_topic",
    "file_contents_unavailable",
    "plan_unavailable",
    "catalog_count",
    "catalog_metadata",
    "catalog_reference",
    "earlier_search",
    "agent_answer",
]
# The sections of the help and privacy pages that answer a question about the
# site itself. The page has a short answer for each. See PROMPT in
# site_section.py for what belongs to which.
SitePart = Literal[
    "help#usage",
    "help#conditions",
    "help#terms",
    "help#no-results",
    "help#contents",
    "help#summary",
    "help#results",
    "help#page",
    "help#limits",
    "help#catalog",
    "privacy#records",
    "privacy#deletion",
    "privacy#processing",
    "privacy#essentials",
]
# The search in force stays as it is.
WITHOUT_SEARCH: set[Reason] = {
    "catalog_metadata",
    "catalog_reference",
    "earlier_search",
    "agent_answer",
}


# Notices about a filter that the search didn't apply.
UNAPPLIED_FILTERS = ("conditions_omitted", "place_exclusion_unapplied")

MAX_TURN_RESPONSE_BYTES = 1024 * 1024
# Before decoding, only the largest possible metadata allowance is known.
MAX_TURN_DOWNLOAD_BYTES = (
    MAX_TURN_RESPONSE_BYTES
    + MAX_TURN_CITATION_BYTES
    + MAX_TURN_LANGUAGE_BYTES
    + MAX_TURN_PRESENTATION_BYTES
)


def turn_response_limit(cards: Iterable[Card | Mapping[str, Any]]) -> int:
    """Count the bytes allowed by the cards actually present in a turn."""
    limit = MAX_TURN_RESPONSE_BYTES
    for card in cards:
        if isinstance(card, Card):
            language, presentation = card.language, card.presentation
            citation = card.citation.model_dump() if card.citation else None
        else:
            language = card.get("language", [])
            presentation = card.get("presentation")
            citation = card.get("citation")
        limit += published_language_bytes(language)
        limit += card_presentation_bytes(presentation)
        limit += card_citation_bytes(citation)
    return limit


def turn_response_budget(data: Mapping[str, Any]) -> int:
    """Leave room for the website's additions when the reply has facets."""
    search = data.get("search") or {}
    limit = turn_response_limit(search.get("cards", ()))
    if search.get("facets") or search.get("alternatives"):
        return limit - 32 * 1024
    return limit


SearchForm = Annotated[str, Field(min_length=1, max_length=MAX_QUERY_CHARS)]


class SearchWords(StrictModel):
    """Public parts of the forms used for candidate retrieval."""

    your_words: SearchForm
    translation: SearchForm | None
    also_looked_for: list[SearchForm] = Field(max_length=MAX_ALTERNATES)
    preferred_place: list[SearchForm] = Field(max_length=MAX_ALTERNATES + 1)
    translation_unavailable: bool
    missing_phrases: list[SearchForm] = Field(max_length=MAX_QUERY_CHARS // 3)


# A site can write one trimmed line, including spaces between words.
ResultNote = Annotated[
    str,
    Field(
        min_length=1,
        max_length=500,
        pattern=r"^\S(?:[^\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]*\S)?$",
    ),
]


def without_search(reason: str, search: object | None):
    """Only text counts leave the active list in place."""
    return reason in WITHOUT_SEARCH or (
        reason == "catalog_count" and search is None
    )


# degraded: the planner was absent, so the latest text ran through CPU
# search alone. New replies commit the literal topic with retrieval_text.
TurnStatus = Literal[
    "ok", "rejected", "clarification_required", "unavailable", "degraded"
]


class TurnResponse(StrictModel):
    """Return a turn to the website.

    The transcript shows message for an answer without a search. For a
    search it shows the result count and followup_notice alongside agent
    replies. The page shows result_note below the summary and ordinary
    notices under About these results.
    The website keeps TRACE_ONLY fields to itself.
    """

    _stage_trace: dict | None = PrivateAttr(default=None)
    _log_codes: dict[str, str] = PrivateAttr(default_factory=dict)
    _let_through: bool | None = PrivateAttr(default=None)
    status: TurnStatus
    message: NoticeString
    state: SearchState
    count_selection: CountSelection | None = OMITTED
    # What the message did to the conditions, unless it was a first question.
    changes: ConditionChanges | None = OMITTED
    search: RetrievalResponse | None = None
    reason: Reason = "none"
    # Only with a refusal: the message asks about the site itself. After the
    # reason unsafe, it may not be searched in spite of the refusal.
    about_site: SitePart | None = OMITTED
    # Log the turn without its question or conditions. See TurnContext.private.
    # Remove after 2027-03-31: old APIs reply with private.
    log_without_question: bool = Field(
        default=False,
        validation_alias=AliasChoices("log_without_question", "private"),
        exclude_if=lambda value: not value,
    )
    notice_details: NoticeDetails | None = OMITTED
    timing_ms: dict[str, float] = Field(default_factory=dict)
    revision: str
    notices: list[NoticeString] = Field(
        default_factory=list, max_length=MAX_NOTICES
    )
    result_note: ResultNote | None = OMITTED
    followup_notice: NoticeString | None = OMITTED
    catalog_sources: list[ResourceLink] | None = Field(
        default=None,
        max_length=MAX_CITATIONS,
        exclude_if=lambda value: value is None,
    )
    catalog_record_id: DatasetId | None = OMITTED
    quotes: list[FileQuote] | None = Field(
        default=None,
        max_length=MAX_QUOTES,
        exclude_if=lambda value: value is None,
    )
    answer: AgentAnswer | None = OMITTED
    version_resource: VersionResource | None = OMITTED
    comparison_visible_count: int | None = Field(
        default=None,
        ge=1,
        le=MAX_TOP_K,
        exclude_if=lambda value: value is None,
    )
    retrieval_text: RetrievalText | None = OMITTED
    search_words: SearchWords | None = OMITTED
    # The text that ranked the datasets, unless it is just the topic. The
    # words of the message that followed it are only in retrieval_text.
    ranking_query: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_QUERY_CHARS,
        exclude_if=lambda value: value is None,
    )
    # The edits applied to the state, or the question about a shown record.
    # Only the website trace keeps it.
    plan: CommittedPlan | None = None

    @property
    def warning_codes(self) -> list[str]:
        """Name for the log what the page can call incomplete."""
        codes: list[str] = [*self.search.warnings] if self.search else []
        if self.search_words and self.search_words.translation_unavailable:
            codes.append("translation_unavailable")
        details = self.notice_details or notice_details(self) or {}
        given = {notice.get("code") for notice in details.get("notices", ())}
        return codes + [code for code in UNAPPLIED_FILTERS if code in given]

    @property
    def is_catalog_turn(self):
        return isinstance(self.plan, CatalogTurnPlan) or without_search(
            self.reason, self.search
        )

    @property
    def is_catalog_count(self):
        return self.reason == "catalog_count" and self.status == "ok"

    @model_validator(mode="after")
    def search_has_its_plan(self):
        if self.is_catalog_turn:
            self._check_catalog_reply()
            return self
        if self.status == "ok" and (
            self.plan is None
            or self.plan.action not in {"new_search", "refine"}
        ):
            raise ValueError("search result needs its executed plan")
        if self.count_selection or self.reason == "catalog_count":
            self._check_count_page()
        return self.suggestions_name_removable_groups()

    def _check_count_page(self):
        if (
            self.status != "ok"
            or not self.search
            or self.search.ranking != "catalog-selection"
            or not self.followup_notice
            or not self.count_selection
            or self.count_selection.scope != self.state
        ):
            raise ValueError("count page needs its selection and answer")

    def _check_catalog_reply(self):
        count = self.is_catalog_count
        if self.search or self.followup_notice or (self.notices and not count):
            raise ValueError("catalog replies do not run search")
        if self.count_selection and not count:
            raise ValueError("only a count can offer a selection")
        if self.reason == "catalog_count" and self.plan is not None:
            raise ValueError("catalog counts do not commit a plan")
        if self.reason in {"catalog_metadata", "earlier_search"} and (
            self.status != "ok"
        ):
            raise ValueError("catalog metadata reply needs ok status")

    def suggestions_name_removable_groups(self):
        if not (search := self.search) or search.filter_suggestions is None:
            return self
        groups = {item.group for item in search.filter_suggestions}
        counts = [item.count for item in search.filter_suggestions]
        shown = {card.dataset_id for card in search.cards}
        if (
            len(search.cards) > SHORT_LIST
            or any(
                item.example and item.example.dataset_id in shown
                for item in search.filter_suggestions
            )
            or search.filter_scope != "index_prefilter"
            or (applied := search.applied_conditions) is None
            or len(counts) != len(groups)
            or not self._valid_removals(applied, groups)
            or ("all" in groups and search.cards)
            or ("place" in groups and is_area_preference(applied.place))
            or (search.cards and len(counts) > MAX_SHORT_LIST_SUGGESTIONS)
            or counts != sorted(counts, reverse=True)
        ):
            raise ValueError("invalid filter suggestions")
        return self

    def _valid_removals(self, applied: Conditions, groups: set[str]):
        available = set(removable_conditions(applied)).intersection(
            removable_conditions(self.state)
        )
        if "all" in groups:
            return groups == {"all"} and bool(self.state.topic and available)
        return groups <= available

    @model_validator(mode="after")
    def note_requires_a_search(self):
        if self.search_words is not None and self.search is None:
            raise ValueError("search_words requires a search")
        if self.result_note is not None and self.search is None:
            raise ValueError("result_note requires a search")
        return self

    @model_validator(mode="after")
    def degraded_is_a_plain_search(self):
        if self.status == "degraded" and self.notices:
            raise ValueError(
                "Use result_note instead of notices for PlainSearch"
            )
        if self.status == "degraded" and (
            self.search is None
            or self.search.status != "ok"
            or self.search.applied_conditions is not None
            or self.search.relevant_count is not None
            or self.plan is not None
        ):
            raise ValueError("a degraded reply is one plain search")
        return self


def as_shown(result: TurnResponse):
    """Save the page order for follow-up questions.

    Of three distinct relevant cards, only card 1 has an unknown format.
    The page shows 2, 3, 1, so "the second one" means API card 3.
    """
    if (search := result.search) is None:
        return result
    cards, count = search.cards, search.relevant_count
    relevant = sorted(
        range(len(cards) if count is None else count),
        key=lambda index: (
            cards[index].condition_status != "match",
            cards[index].condition_parts.get("place") == "unknown",
        ),
    )
    order, seen = [], set()
    for group in (relevant, range(len(relevant), len(cards))):
        representatives, copies = separate_copies(
            ((index, cards[index].presentation) for index in group), seen
        )
        order += representatives
        order += copies
    return result.model_copy(update={"search": search.reordered(order)})


# Private response fields the website removes before replying to the browser.
TRACE_ONLY = {
    "count_selection": True,
    "log_without_question": True,
    "plan": True,
    "catalog_record_id": True,
    "search": {
        "rerank_scores": True,
        "cards": {"__all__": {"organization_id"}},
    },
    "retrieval_text": True,
    "ranking_query": True,
}
