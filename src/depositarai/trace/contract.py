"""Validate the one trace contract shared by producers and private tools."""

import math
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Annotated, Any, Literal, get_args

from pydantic import AliasChoices, Field, field_validator, model_validator

from depositarai.api.conversation.wire.turn_plan import (
    CommittedPlan,
    TurnPlan,
)
from depositarai.api.conversation.wire.turn_replies import without_search
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.relevance import valid_relevance_prefix
from depositarai.api.retrieval.schemas import (
    CardConditionStatus,
    ConditionCounts,
    ConditionName,
    ConditionPart,
    Conditions,
    FilterScope,
    QueryContext,
    Ranking,
    RerankStatus,
    SearchStatus,
    TemporalCoverage,
)
from depositarai.api.shared.rerank_replay import validate_replay
from depositarai.api.shared.schemas import OMITTED, StrictModel
from depositarai.api.shared.stage_contract import OverviewStage, TurnStages
from depositarai.catalog.policy import SHA256_RE, InferredLanguage
from depositarai.catalog.query import MAX_QUERY_CHARS, MAX_TOP_K
from depositarai.limits import LIMITS

from .limits import MAXIMA

# Records last a week, so an older version needs no reader here.
TRACE_VERSION = 7
# Version 7 readers treat "catalog_count" as a reply without a search.
COUNT_PAGE_REASON = "catalog_count_page"
# People agree to words, and each record names the version that they read. The
# words are in web/src/privacy/consent.ts and in the panel of the search page.
ConsentVersion = Literal["search-trace-v3", "search-trace-v4"]
# Remove after 2027-01-31, with "search-trace-v3" above: a page that was open
# before the release shows these words, and sends the version that the policy
# names.
PREVIOUS_NOTICE_VERSION = "search-trace-v3"
LEGACY_NOTICE_VERSION = "search-trace-v2"
CaptureStatus = Literal[
    "disabled",
    "ready",
    "queued",
    "captured",
    "oversize",
    "queue_full",
    "session_limit",
    "network_limit",
    "total_limit",
    "unavailable",
    "revoked",
    "incomplete",
    "shutdown",
    "projection_invalid",
]
DeletionStatus = Literal["none", "pending", "complete", "unavailable"]
CAPTURE_STATUSES = frozenset(get_args(CaptureStatus))
DELETION_STATUSES = frozenset(get_args(DeletionStatus))
TraceGap = Literal["upstream_unavailable", "result_unavailable", "cancelled"]
UnavailableField = Literal[
    "branch_candidates_and_scores",
    "rrf_candidate_order_and_scores",
    "model_identity",
    "runtime_config_identity",
    "catalog_identity",
    "backend_identity",
    "bff_identity",
    "backend_timing",
    "reranker_complete_order",
    "reranker_scores",
    "executed_plan",
    "reranker_replay",
    "stage_observations",
]
# Fields that a turn lacks until its stage evidence supplies them.
UNAVAILABLE_TRACE = [
    "branch_candidates_and_scores",
    "rrf_candidate_order_and_scores",
    "reranker_complete_order",
    "model_identity",
    "runtime_config_identity",
]


# Remove after 2027-03-31: the manifests of shared searches use the old key.
_SEARCH_ID = AliasChoices("shared_search_id", "test_session_id")


class CaptureChoice(StrictModel):
    capture: bool = False
    consent_version: ConsentVersion | None = None


class WithdrawChoice(StrictModel):
    capture: bool

    @field_validator("capture")
    @staticmethod
    def only_withdraw(value: bool):
        if value:
            raise ValueError("trace_withdraw_only")
        return value


def utc_timestamp(value: str):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(
        parsed
    ):
        raise ValueError("trace_timestamp_invalid")
    return value


class Consent(StrictModel):
    # Remove after 2027-01-31: shared searches from before December 26, 2026
    # have notice_version, and a list would leave them out.
    consent_version: ConsentVersion = Field(
        validation_alias=AliasChoices("consent_version", "notice_version")
    )
    consented_at: str = Field(min_length=20, max_length=40)

    valid_stamp = field_validator("consented_at")(utc_timestamp)


class TraceInput(StrictModel):
    # An edit uses the previous topic, or the restored one for a restore.
    query: str = Field(max_length=MAX_QUERY_CHARS)
    top_k: int = Field(ge=1, le=MAX_TOP_K)


class TraceCard(StrictModel):
    rank: int = Field(ge=1, le=MAX_TOP_K)
    dataset_id: str = Field(min_length=1, max_length=128)
    title: str = Field(max_length=512)
    resource_formats: list[str] = Field(max_length=256)
    temporal_coverage: TemporalCoverage
    inferred_language: InferredLanguage | None = OMITTED
    condition_status: CardConditionStatus
    condition_parts: dict[ConditionName, ConditionPart]
    rerank_score: Annotated[float, Field(allow_inf_nan=False)] | None


class TraceSearch(StrictModel):
    request_id: str = Field(max_length=128)
    revision: str = Field(max_length=128)
    catalog_manifest_sha256: str = Field(pattern=SHA256_RE.pattern)
    status: SearchStatus
    cards: list[TraceCard] = Field(max_length=MAX_TOP_K)
    ranking: Ranking
    rerank_status: RerankStatus
    candidate_count: int = Field(ge=0, le=MAX_TOP_K)
    condition_counts: ConditionCounts
    warnings: list[str] = Field(max_length=32)
    filter_scope: FilterScope
    parsed_conditions: Conditions
    applied_conditions: Conditions | None
    relevant_count: int | None = Field(ge=0, le=MAX_TOP_K)
    rerank_replay: dict | None = None

    @model_validator(mode="after")
    def scores_agree_with_relevance(self):
        scores = [
            card.rerank_score
            for card in self.cards
            if card.rerank_score is not None
        ]
        if not scores:
            return self
        if len(scores) != len(self.cards) or not valid_relevance_prefix(
            scores, self.relevant_count
        ):
            raise ValueError("trace_scores_invalid")
        return self

    @model_validator(mode="after")
    def replay_matches_search(self):
        if self.rerank_replay is None:
            return self
        if self.status != "ok" or self.rerank_status != "applied":
            raise ValueError("trace_replay_ranking_invalid")
        validate_replay(
            self.rerank_replay,
            [card.dataset_id for card in self.cards],
            self.revision,
            self.catalog_manifest_sha256,
        )
        return self


class ConditionEdits(StrictModel):
    """The executed edits and the conditions that the search ran."""

    kind: Literal["condition_edits"] = "condition_edits"
    plan: CommittedPlan | None
    parsed_conditions: Conditions | None
    applied_conditions: Conditions | None


class TraceOutput(StrictModel):
    version: int = Field(ge=0, le=LIMITS["searchQuestions"])
    status: Literal[
        "ok", "rejected", "clarification_required", "unavailable", "degraded"
    ]
    reason: str = Field(max_length=128)
    message: str = Field(max_length=4096)
    state: SearchState
    # The website prepends the separate follow-up to four packed notices.
    notices: list[str] = Field(max_length=5)
    search: TraceSearch | None


class TraceIdentities(StrictModel):
    bff_revision: str | None = Field(pattern=r"^[0-9a-f]{40}$")
    backend_revision: str | None = Field(pattern=r"^[0-9a-f]{40}$")
    catalog_manifest_sha256: str | None = Field(pattern=SHA256_RE.pattern)
    capture_config_sha256: str = Field(pattern=SHA256_RE.pattern)
    model_identity: None = None


class CaptureCompleteness(StrictModel):
    complete: bool
    gaps: list[TraceGap] = Field(max_length=32)

    @model_validator(mode="after")
    def coherent(self):
        if self.complete and self.gaps:
            raise ValueError("trace_completeness_invalid")
        return self


class TraceRecord(StrictModel):
    shared_search_id: str = Field(
        pattern=r"^[0-9a-f]{32}$", validation_alias=_SEARCH_ID
    )


class TraceMarker(TraceRecord):
    trace_version: int = Field(ge=1, le=1)
    writer_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class TraceManifest(TraceMarker):
    created_at: int | float
    expires_at: int | float
    turns: list[int]
    gaps: list[dict]
    sealed: bool


class TraceEvent(TraceRecord):
    trace_version: Literal[7]
    epoch: int = Field(ge=0)
    turn: int = Field(ge=1, le=MAXIMA["max_turns"])
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    upstream_request_id: str | None = Field(max_length=128)
    timestamp: str = Field(min_length=20, max_length=40)
    consent: Consent
    context: QueryContext
    input: TraceInput
    state_before: SearchState
    pending_before: str | None = Field(max_length=512)
    execution: ConditionEdits
    state_after: SearchState
    pending_after: str | None = Field(max_length=512)
    output: TraceOutput
    stages: TurnStages | None
    overview: OverviewStage
    identities: TraceIdentities
    timing_ms: dict[Literal["bff_total", "backend_total"], float]
    capture: CaptureCompleteness
    unavailable_trace: list[UnavailableField] = Field(max_length=32)

    @field_validator("trace_version", mode="before")
    @staticmethod
    def integer_version(value: Any):
        if type(value) is not int:
            raise ValueError("trace_version_invalid")
        return value

    valid_stamp = field_validator("timestamp")(utc_timestamp)

    @field_validator("timing_ms")
    @staticmethod
    def finite_timings(
        value: dict[Literal["bff_total", "backend_total"], float],
    ):
        if "bff_total" not in value or any(
            not math.isfinite(item) or item < 0 for item in value.values()
        ):
            raise ValueError("trace_timing_invalid")
        return value

    def _state_without_plan(self):
        """A search without a plan has the question as its whole topic."""
        if (
            self.output.status == "degraded"
            and self.output.search is not None
            and self.execution.plan is None
            and self.state_after != self.state_before
        ):
            return SearchState(topic=self.input.query)
        return self.state_before

    @model_validator(mode="after")
    def replayable(self):
        """A committed turn equals its plan applied to the prior state;
        any other turn leaves the state unchanged, or searches for its
        question."""
        plan = self.execution.plan
        if not self.input.query and not self._browse_edit(plan):
            raise ValueError("trace_query_missing")
        no_search = without_search(self.output.reason, self.output.search)
        if self.output.reason == COUNT_PAGE_REASON or (
            self.output.reason == "catalog_count" and self.output.search
        ):
            self._check_count_page()
        if no_search and (
            isinstance(plan, TurnPlan)
            or self.output.search is not None
            or (
                self.output.reason in {"agent_answer", "catalog_count"}
                and plan is not None
            )
        ):
            raise ValueError("trace_catalog_metadata_has_search")
        if self.output.status != "ok" or no_search:
            expected = self._state_without_plan()
        elif not isinstance(plan, TurnPlan):
            raise ValueError("trace_plan_missing")
        else:
            expected = plan.apply(self.state_before)
        if expected != self.state_after or expected != self.output.state:
            raise ValueError("trace_replay_mismatch")
        return self

    def _check_count_page(self):
        search = self.output.search
        if (
            self.output.status != "ok"
            or search is None
            or search.ranking != "catalog-selection"
        ):
            raise ValueError("trace_invalid_count_page")

    def _browse_edit(self, plan: CommittedPlan | None):
        """A restore can open a topicless count from any prior state."""
        if not isinstance(plan, TurnPlan):
            return False
        if plan.action == "refine":
            return self.state_before.browse
        search = self.output.search
        return plan.browse and (
            self.output.status != "ok"
            if search is None
            else search.ranking == "catalog-selection"
        )

    @model_validator(mode="after")
    def overview_matches_cards(self):
        """The overview lists relevant cards in the order of the page."""
        selected = self.overview.dataset_ids
        if not selected:
            return self
        search = self.output.search
        if search is None or not search.relevant_count:
            raise ValueError("trace_overview_without_relevant_cards")
        if selected != [
            card.dataset_id
            for card in search.cards[: search.relevant_count]
            if card.dataset_id in selected
        ]:
            raise ValueError("trace_overview_datasets_invalid")
        return self


class OverviewUpdate(StrictModel):
    shared_search_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    epoch: int = Field(ge=0)
    turn: int = Field(ge=1, le=MAXIMA["max_turns"])
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    overview_update: OverviewStage


def validate_event(value: Mapping[str, Any]):
    """Return a detached whitelist, rejecting additional fields."""
    return TraceEvent.model_validate(value).model_dump()
