"""Define validated conversation turn replies for the API and browser."""

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

from depositarai.api.retrieval.metadata import (
    MAX_TURN_CITATION_BYTES,
    MAX_TURN_LANGUAGE_BYTES,
    MAX_TURN_PRESENTATION_BYTES,
    card_citation_bytes,
    card_presentation_bytes,
    published_language_bytes,
    separate_copies,
)
from depositarai.api.retrieval.schemas import (
    Card,
    Conditions,
    ResourceLink,
    RetrievalResponse,
    RetrievalText,
    checked_resource_url,
)
from depositarai.api.shared.schemas import OMITTED, StrictModel
from depositarai.catalog.query import MAX_QUERY_CHARS, MAX_TOP_K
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
from .notice_codes import NoticeDetails, NoticeString
from .turn_plan import CatalogTurnPlan, CommittedPlan
from .types import ConditionChanges, DatasetId, SearchState


class VersionResource(StrictModel):
    name: str = Field(min_length=1, max_length=MAX_RESOURCE_NAME_CHARS)
    date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    url: str = Field(max_length=MAX_URL_CHARS)

    @field_validator("url")
    @classmethod
    def canonical_url(cls, value: str):
        return checked_resource_url(value, "invalid version resource URL")


MAX_QUOTES = 3


class FileQuote(StrictModel):
    """A passage from a file, word for word, or the names of its columns."""

    dataset_id: DatasetId
    dataset_title: str = Field(max_length=250)
    file: ResourceLink
    text: str = Field(
        min_length=1, max_length=MAX_COLUMN_TOTAL_CHARS + MAX_COLUMNS
    )


class AgentAnswer(StrictModel):
    """The agent that wrote the message, and the results of its tools."""

    agent: Name
    title: AgentTitle
    displays: list[Text | Table | List] = Field(max_length=4)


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
# The search in force stays as it is.
WITHOUT_SEARCH: set[Reason] = {
    "catalog_count",
    "catalog_metadata",
    "catalog_reference",
    "earlier_search",
    "agent_answer",
}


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
    if search.get("facets"):
        return limit - 32 * 1024
    return limit


class TurnResponse(StrictModel):
    """Return a turn to the website.

    The transcript shows message for an answer without a search. For a
    search it shows the result count and followup_notice alongside agent
    replies. The page puts ordinary notices under About these results.
    The website keeps TRACE_ONLY fields to itself.
    """

    _stage_trace: dict | None = PrivateAttr(default=None)
    _verdicts: dict[str, str] = PrivateAttr(default_factory=dict)
    _let_through: bool | None = PrivateAttr(default=None)
    # degraded: the planner was absent, so the latest text ran through CPU
    # search alone. New replies commit the literal topic with retrieval_text.
    status: Literal[
        "ok", "rejected", "clarification_required", "unavailable", "degraded"
    ]
    message: NoticeString
    state: SearchState
    # What the message did to the conditions, unless it was a first question.
    changes: ConditionChanges | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    search: RetrievalResponse | None = None
    reason: Reason = "none"
    # Log the turn without its question or conditions. See TurnContext.private.
    # Remove after 2027-03-31: old APIs reply with private.
    log_without_question: bool = Field(
        default=False,
        validation_alias=AliasChoices("log_without_question", "private"),
        exclude_if=lambda value: not value,
    )
    notice_details: NoticeDetails | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    timing_ms: dict[str, float] = Field(default_factory=dict)
    revision: str
    notices: list[NoticeString] = Field(default_factory=list, max_length=4)
    followup_notice: NoticeString | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    catalog_sources: list[ResourceLink] | None = Field(
        default=None, max_length=8, exclude_if=lambda value: value is None
    )
    catalog_record_id: DatasetId | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    quotes: list[FileQuote] | None = Field(
        default=None,
        max_length=MAX_QUOTES,
        exclude_if=lambda value: value is None,
    )
    answer: AgentAnswer | None = OMITTED
    version_resource: VersionResource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    comparison_visible_count: int | None = Field(
        default=None,
        ge=1,
        le=MAX_TOP_K,
        exclude_if=lambda value: value is None,
    )
    retrieval_text: RetrievalText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The text that ranked the datasets, unless it is just the topic.
    ranking_query: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_QUERY_CHARS,
        exclude_if=lambda value: value is None,
    )
    # The edits applied to the state, or the question about a shown record.
    # Only the website trace keeps it.
    plan: CommittedPlan | None = None

    @model_validator(mode="after")
    def search_has_its_plan(self):
        if (
            isinstance(self.plan, CatalogTurnPlan)
            or self.reason in WITHOUT_SEARCH
        ):
            if self.search or self.followup_notice or self.notices:
                raise ValueError("catalog replies do not run search")
            if self.reason == "catalog_count" and self.plan is not None:
                raise ValueError("catalog counts do not commit a plan")
            if self.reason in {"catalog_metadata", "earlier_search"} and (
                self.status != "ok"
            ):
                raise ValueError("catalog metadata reply needs ok status")
            return self
        if self.status == "ok" and (
            self.plan is None
            or self.plan.action not in {"new_search", "refine"}
        ):
            raise ValueError("search result needs its executed plan")
        return self.suggestions_name_removable_groups()

    def suggestions_name_removable_groups(self):
        if not (search := self.search) or search.filter_suggestions is None:
            return self
        groups = {item.group for item in search.filter_suggestions}
        counts = [item.count for item in search.filter_suggestions]
        if (
            len(search.cards) >= 3
            or any(
                item.example
                and (
                    search.cards
                    or item.group == "all"
                    or item.group.endswith("_exclude")
                )
                for item in search.filter_suggestions
            )
            or search.filter_scope != "index_prefilter"
            or (applied := search.applied_conditions) is None
            or len(counts) != len(groups)
            or not self._valid_removals(applied, groups)
            or ("all" in groups and search.cards)
            or ("place" in groups and is_area_preference(applied.place))
            or (search.cards and (len(counts) > 2 or sum(counts) > MAX_TOP_K))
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
    def degraded_is_a_plain_search(self):
        if self.status == "degraded" and (
            self.search is None
            or self.search.status != "ok"
            or self.search.applied_conditions is not None
            or self.search.relevant_count is not None
            or self.plan is not None
            or self.notices
        ):
            raise ValueError("a degraded reply is one plain search")
        return self


def as_shown(result: TurnResponse):
    """Put the cards in the order of the page, so that all count alike.

    First come the relevant cards that meet every condition, then the other
    relevant ones, then the copies that the page folds. Weaker cards follow,
    and their copies come last.

    If only the first of five relevant cards has an unconfirmed format,
    the page shows cards 2, 3, 4, 5, 1. The next question uses that saved
    order, so "the second one" means card 3 of the original reply.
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


# Optional extension to the strict API-to-BFF turn response.
# Remove after 2027-03-31: distinguish the previous website on /v1/turn.
TURN_CONTRACT_HEADER = "X-Depositar-Turn-Contract"
OVERVIEW_PUBLISHER_HEADER = "X-Depositar-Overview-Publishers"

# Private response fields the website removes before replying to the browser.
TRACE_ONLY = {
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
