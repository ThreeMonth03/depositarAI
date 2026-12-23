"""Validate the one trace contract shared by producers and private tools."""

# Each version of a record replaces inherited fields, such as its number.
# pyright: reportIncompatibleVariableOverride=false

import math
from datetime import datetime, timezone
from typing import Annotated, ClassVar, Literal, get_args

from pydantic import Field, ValidationInfo, field_validator, model_validator

from depositarai.api.conversation.planner_models import CommittedPlan, TurnPlan
from depositarai.api.conversation.wire_types import SearchState
from depositarai.api.retrieval.schemas import (
    ConditionCounts,
    ConditionName,
    Conditions,
    QueryContext,
    TemporalCoverage,
    valid_relevance_prefix,
)
from depositarai.api.shared.schemas import StrictModel
from depositarai.api.shared.stage_contract import (
    LegacyOverviewStage,
    OverviewStage,
    TurnStages,
)
from depositarai.catalog.policy import InferredLanguage
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.reranker.contract import (
    ReplayCoverageError,
    check_replay_query_consent,
    validate_legacy_replay,
    validate_replay,
)

# Event schema. 2: conditions-v1 format groups and per-condition card labels.
# 3: the executed plan, relevant_count and each card's reranker score.
# 4: compact reranker replay evidence for the returned cards.
# 5: stage evidence. 6: exact reranker wording, batch and version evidence.
# 7: structured overview verdicts and final citation presence.
TRACE_VERSION = 7
NOTICE_VERSION = "search-trace-v3"
LEGACY_NOTICE_VERSION = "search-trace-v2"
CaptureStatus = Literal[
    "disabled",
    "ready",
    "queued",
    "captured",
    "oversize",
    "queue_full",
    "session_limit",
    "visitor_limit",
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
    "reranker_scores_and_complete_order",
    "model_identity",
    "runtime_config_identity",
    "catalog_identity",
    "backend_identity",
    "bff_identity",
    "backend_timing",
    "legacy_conditions",
    "reranker_complete_order",
    "reranker_scores",
    "executed_plan",
    "reranker_replay",
    "stage_observations",
]
# Fields unavailable even when a version 4 event contains card replay data.
UNAVAILABLE_TRACE = [
    "branch_candidates_and_scores",
    "rrf_candidate_order_and_scores",
    "reranker_complete_order",
    "model_identity",
    "runtime_config_identity",
]


class CaptureChoice(StrictModel):
    capture: bool = False
    notice_version: (
        Literal["search-trace-v1", "search-trace-v2", "search-trace-v3"] | None
    ) = None


class WithdrawChoice(StrictModel):
    capture: bool

    @field_validator("capture")
    @staticmethod
    def only_withdraw(value):
        if value:
            raise ValueError("trace_withdraw_only")
        return value


def utc_timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(
        parsed
    ):
        raise ValueError("trace_timestamp_invalid")
    return value


class Consent(StrictModel):
    notice_version: Literal["search-trace-v1"]
    consented_at: str = Field(min_length=20, max_length=40)

    @field_validator("consented_at")
    @staticmethod
    def valid_stamp(value):
        return utc_timestamp(value)


class TraceInput(StrictModel):
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    top_k: int = Field(ge=1, le=20)


class LegacyExecution(StrictModel):
    kind: Literal["legacy_conditions"] = "legacy_conditions"
    parsed_conditions: Conditions | None = None
    applied_conditions: Conditions | None = None


class SQLExecution(StrictModel):
    """Reserve the SQL union for handmade fixtures."""

    kind: Literal["validated_sql"]
    sql: str = Field(min_length=1, max_length=8192)
    parameters: dict[str, str | int | float | bool | None] = Field(
        max_length=32
    )
    fixture_only: Literal[True]

    @field_validator("fixture_only", mode="before")
    @staticmethod
    def explicit_fixture(value):
        if value is not True:
            raise ValueError("trace_fixture_required")
        return value


class TraceCard(StrictModel):
    rank: int = Field(ge=1, le=20)
    dataset_id: str = Field(min_length=1, max_length=128)
    title: str = Field(max_length=512)
    resource_formats: list[str] = Field(max_length=256)
    temporal_coverage: TemporalCoverage
    inferred_language: InferredLanguage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    condition_status: Literal["match", "unknown", "not_checked"]
    condition_parts: dict[ConditionName, Literal["match", "unknown"]]


class TraceSearch(StrictModel):
    request_id: str = Field(max_length=128)
    revision: str = Field(max_length=128)
    catalog_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["ok", "unavailable"]
    cards: list[TraceCard] = Field(max_length=20)
    ranking: Literal[
        "opensearch-haystack-rrf", "nvidia-rerank", "catalog-selection"
    ]
    rerank_status: Literal["disabled", "not_run", "applied", "fallback"]
    candidate_count: int = Field(ge=0, le=20)
    condition_counts: ConditionCounts
    warnings: list[str] = Field(max_length=32)
    filter_scope: Literal["none", "index_prefilter", "catalog_selection"]
    parsed_conditions: Conditions
    applied_conditions: Conditions | None


class TraceOutput(StrictModel):
    version: int = Field(ge=0, le=20)
    status: Literal[
        "ok", "rejected", "clarification_required", "unavailable", "degraded"
    ]
    reason: str = Field(max_length=128)
    message: str = Field(max_length=4096)
    state: SearchState
    notices: list[str] = Field(max_length=4)
    search: TraceSearch | None


class TraceIdentities(StrictModel):
    bff_revision: str | None = Field(pattern=r"^[0-9a-f]{40}$")
    backend_revision: str | None = Field(pattern=r"^[0-9a-f]{40}$")
    catalog_manifest_sha256: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    capture_config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_identity: None = None


class CaptureCompleteness(StrictModel):
    complete: bool
    gaps: list[TraceGap] = Field(max_length=32)

    @model_validator(mode="after")
    def coherent(self):
        if self.complete and self.gaps:
            raise ValueError("trace_completeness_invalid")
        return self


class TraceEvent(StrictModel):
    trace_version: Literal[2]
    test_session_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    epoch: int = Field(ge=0)
    turn: int = Field(ge=1, le=100)
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    upstream_request_id: str | None = Field(max_length=128)
    timestamp: str = Field(min_length=20, max_length=40)
    consent: Consent
    context: QueryContext
    input: TraceInput
    state_before: SearchState
    pending_before: str | None = Field(max_length=512)
    execution: Annotated[
        LegacyExecution | SQLExecution, Field(discriminator="kind")
    ]
    state_after: SearchState
    pending_after: str | None = Field(max_length=512)
    output: TraceOutput
    identities: TraceIdentities
    timing_ms: dict[Literal["bff_total", "backend_total"], float]
    capture: CaptureCompleteness
    unavailable_trace: list[UnavailableField] = Field(max_length=32)

    @field_validator("trace_version", mode="before")
    @staticmethod
    def integer_version(value):
        if type(value) is not int:
            raise ValueError("trace_version_invalid")
        return value

    @field_validator("timestamp")
    @staticmethod
    def valid_stamp(value):
        return utc_timestamp(value)

    @field_validator("timing_ms")
    @staticmethod
    def finite_timings(value):
        if "bff_total" not in value or any(
            not math.isfinite(item) or item < 0 for item in value.values()
        ):
            raise ValueError("trace_timing_invalid")
        return value


class TraceCardV3(TraceCard):
    rerank_score: Annotated[float, Field(allow_inf_nan=False)] | None


class TraceSearchV3(TraceSearch):
    cards: list[TraceCardV3] = Field(max_length=20)
    relevant_count: int | None = Field(ge=0, le=20)

    @model_validator(mode="after")
    def scores_agree_with_relevance(self):
        scores = [card.rerank_score for card in self.cards]
        if all(score is None for score in scores):
            return self
        if any(
            score is None for score in scores
        ) or not valid_relevance_prefix(scores, self.relevant_count):
            raise ValueError("trace_scores_invalid")
        return self


class TraceOutputV3(TraceOutput):
    search: TraceSearchV3 | None


# Older releases also recorded how the planner reached a plan.
_RETIRED_PLAN_FIELDS = {
    "topic_zh",
    "relative_time",
    "negated_time",
    "clarification",
    "place_evidence",
    "period_selection",
    "decisions",
    "time_clear_text",
    "mention_roles",
    "mention_signature",
    "resource_target",
}


class ConditionEdits(StrictModel):
    """The executed edits and the conditions that the search ran."""

    kind: Literal["condition_edits"] = "condition_edits"
    plan: CommittedPlan | None
    parsed_conditions: Conditions | None
    applied_conditions: Conditions | None

    @field_validator("plan", mode="before")
    @classmethod
    def executed_edits(cls, plan):
        """Read the edits of an older trace, which can also hold refusals."""
        if not isinstance(plan, dict):
            return plan
        if plan.get("action") in {"clarify", "reject"}:
            return None
        return {
            name: value
            for name, value in plan.items()
            if name not in _RETIRED_PLAN_FIELDS
        }


class TraceEventV3(TraceEvent):
    trace_version: Literal[3]
    execution: ConditionEdits
    output: TraceOutputV3

    @model_validator(mode="after")
    def replayable(self):
        """A committed turn equals its plan applied to the prior state;
        any other turn leaves the state unchanged."""
        plan = self.execution.plan
        if self.output.reason == "catalog_metadata" and (
            plan or self.output.search
        ):
            raise ValueError("trace_catalog_metadata_has_search")
        if (
            self.output.status != "ok"
            or self.output.reason == "catalog_metadata"
        ):
            expected = self.state_before
        elif not isinstance(plan, TurnPlan):
            raise ValueError("trace_plan_missing")
        else:
            expected = plan.apply(self.state_before)
        if expected != self.state_after or expected != self.output.state:
            raise ValueError("trace_replay_mismatch")
        return self


class TraceSearchReplay(TraceSearchV3):
    rerank_replay: dict | None

    @model_validator(mode="after")
    def replay_requires_ranking(self):
        if self.rerank_replay is not None and (
            self.status != "ok" or self.rerank_status != "applied"
        ):
            raise ValueError("trace_replay_ranking_invalid")
        return self


class TraceSearchV4(TraceSearchReplay):
    @model_validator(mode="after")
    def replay_matches_cards(self):
        if self.rerank_replay is not None:
            validate_legacy_replay(
                self.rerank_replay, [card.dataset_id for card in self.cards]
            )
        return self


class TraceOutputV4(TraceOutputV3):
    search: TraceSearchV4 | None


class TraceEventV4(TraceEventV3):
    trace_version: Literal[4]
    output: TraceOutputV4

    @model_validator(mode="after")
    def legacy_replay_queries_were_already_recorded(self):
        search = self.output.search
        if (
            self.trace_version in {4, 5}
            and search is not None
            and search.rerank_replay is not None
        ):
            check_replay_query_consent(
                search.rerank_replay,
                {self.input.query, self.state_after.topic},
            )
        return self


class StageConsent(Consent):
    notice_version: Literal["search-trace-v2"]


class TraceEventV5(TraceEventV4):
    trace_version: Literal[5]
    consent: StageConsent
    stages: TurnStages | None
    overview: LegacyOverviewStage
    allow_overview_subset: ClassVar[bool] = False

    @model_validator(mode="after")
    def overview_matches_cards(self):
        if not self.overview.dataset_ids:
            return self
        search = self.output.search
        if search is None or not search.relevant_count:
            raise ValueError("trace_overview_without_relevant_cards")
        relevant = search.cards[: search.relevant_count]
        if self.allow_overview_subset:
            selected = set(self.overview.dataset_ids)
            expected = [
                card.dataset_id
                for card in relevant
                if card.dataset_id in selected
            ]
        else:
            expected = [card.dataset_id for card in relevant[:5]]
        if self.overview.dataset_ids != expected:
            raise ValueError("trace_overview_datasets_invalid")
        return self


class TraceSearchV6(TraceSearchReplay):
    rerank_replay: dict | None = None

    @model_validator(mode="after")
    def replay_matches_search(self, info: ValidationInfo):
        if self.rerank_replay is None:
            return self
        try:
            validate_replay(
                self.rerank_replay,
                [card.dataset_id for card in self.cards],
                self.revision,
                self.catalog_manifest_sha256,
            )
        except ReplayCoverageError:
            if not (info.context or {}).get("offline_quality"):
                raise
        return self


class TraceOutputV6(TraceOutputV3):
    search: TraceSearchV6 | None


class RerankConsent(Consent):
    notice_version: Literal["search-trace-v3"]


class TraceEventV6(TraceEventV5):
    trace_version: Literal[6]
    consent: RerankConsent
    output: TraceOutputV6


class TraceEventV7(TraceEventV6):
    trace_version: Literal[7]
    overview: OverviewStage
    allow_overview_subset = True


class OverviewUpdate(StrictModel):
    test_session_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    epoch: int = Field(ge=0)
    turn: int = Field(ge=1, le=100)
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    overview_update: OverviewStage


EVENT_MODELS = {
    2: TraceEvent,
    3: TraceEventV3,
    4: TraceEventV4,
    5: TraceEventV5,
    6: TraceEventV6,
    7: TraceEventV7,
}


def validate_event(value):
    """Return a detached whitelist, rejecting additional fields."""
    return _validate_event(value, context=None)


def validate_quality_event(value):
    """Read a trace for offline scoring of reranker candidate coverage."""
    normalized = value
    if type(value) is dict and value.get("trace_version") in (5, 6):
        normalized = dict(value, stages=_quality_stages(value.get("stages")))
    event = _validate_event(normalized, context={"offline_quality": True})
    if event["trace_version"] == 6:
        # Defaults let validation proceed without replacing missing evidence.
        stages = value.get("stages")
        if "stages" not in value:
            del event["stages"]
        elif type(stages) is dict and "rerank" not in stages["status"]:
            del event["stages"]["status"]["rerank"]
    return event


def _quality_stages(stages):
    if type(stages) is not dict:
        return stages
    stages = {"rerank": [], **stages}
    status = stages.get("status")
    if type(status) is dict:
        stages["status"] = {"rerank": "unmeasured", **status}
    return stages


def _validate_event(value, *, context):
    version = value.get("trace_version") if type(value) is dict else None
    model = EVENT_MODELS.get(version) if type(version) is int else None
    if model is None:
        raise ValueError("trace_version_invalid")
    return model.model_validate(value, context=context).model_dump()
