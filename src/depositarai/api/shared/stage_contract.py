"""Validate bounded stage evidence at the API and trace boundaries."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from depositarai.catalog.choices import CATALOG_FIELDS, CatalogField
from depositarai.reranker.contract import MAX_BATCH_METRICS

from .schemas import StrictModel
from .stages import (
    LEGACY_TURN_STAGES,
    MAX_DRAFT_SOURCES,
    MAX_EXCERPT,
    MAX_MODEL_CALLS,
    MAX_OVERVIEW_CANDIDATES,
    MAX_OVERVIEW_INPUTS,
    TURN_STAGES,
    Action,
    ConditionOutcome,
    ModelMetric,
    ModelStage,
    StageName,
    legacy_safe_excerpt,
)

Status = Literal["executed", "failed", "skipped", "unmeasured"]
DatasetID = Annotated[
    str, Field(pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
]
Score = Annotated[float, Field(allow_inf_nan=False)]
ConditionState = Literal["match", "outside", "unknown", "not_checked"]


class Candidate(StrictModel):
    dataset_id: DatasetID
    score: Score | None


class Recall(StrictModel):
    form: int = Field(ge=0, le=3)
    candidates: list[Candidate] = Field(max_length=20)


class ConditionCheck(StrictModel):
    dataset_id: DatasetID
    state: ConditionState
    parts: dict[
        Literal["time", "formats", "extensions", CatalogField],
        ConditionState,
    ] = Field(max_length=3 + len(CATALOG_FIELDS))
    retained: bool


Milliseconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Metric = Annotated[int | float, Field(ge=0, lt=2**63)]
ModelCalls = dict[
    ModelStage,
    Annotated[
        list[dict[ModelMetric | Literal["model_http_ms"], Metric]],
        Field(max_length=MAX_MODEL_CALLS),
    ],
]


class RerankBatch(StrictModel):
    prompt_eval_count: int = Field(ge=0, lt=2**63)
    eval_count: Literal[0]
    eval_duration: int = Field(ge=0, lt=2**63)


class RerankCall(StrictModel):
    model_http_ms: Milliseconds
    batches: list[RerankBatch] = Field(max_length=MAX_BATCH_METRICS)


PlanningField = Literal["time", "formats", "extensions", "place", CatalogField]


PlanningAction = Annotated[Action, Field(strict=False)]
Outcome = Annotated[ConditionOutcome, Field(strict=False)]


class CheckedPlan(StrictModel):
    action: PlanningAction
    fields: list[PlanningField] = Field(max_length=7)


class CommittedState(StrictModel):
    action: PlanningAction
    has_topic: bool
    browse: bool
    outcomes: dict[
        Literal[PlanningField, "unsupported", "unapplied_time"],
        Annotated[list[Outcome], Field(max_length=5)],
    ] = Field(max_length=9)


class PlanningTrace(StrictModel):
    Read: (
        list[
            Literal[
                "text",
                "pending",
                "condition_row",
                "map_area",
                "language",
                "date",
            ]
        ]
        | None
    ) = Field(default=None, exclude_if=lambda value: value is None)
    Propose: PlanningAction | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    Check: CheckedPlan | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    Commit: CommittedState | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class TurnStages(StrictModel):
    model_calls: ModelCalls = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    rerank_calls: list[RerankCall] = Field(
        default_factory=list,
        max_length=MAX_MODEL_CALLS,
        exclude_if=lambda value: not value,
    )
    status: dict[StageName, Status]
    planning: PlanningTrace | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    discarded_catalog_fields: list[
        Literal[CatalogField, "catalog_pairing"]
    ] = Field(
        default_factory=list,
        max_length=4,
        exclude_if=lambda fields: not fields,
    )
    first_recall_failure: Literal["bm25", "vector", "index_filter"] | None
    supplemental_recall_failures: int = Field(
        default=0, ge=0, exclude_if=lambda count: count == 0
    )
    bm25: list[Recall] = Field(max_length=4)
    vector: list[Recall] = Field(max_length=4)
    # Four forms per lexical and vector branch, plus three exact lookups.
    index_filter: dict[DatasetID, ConditionState] = Field(max_length=163)
    rrf: list[Candidate] = Field(max_length=40)
    conditions: list[ConditionCheck] = Field(max_length=40)
    rerank: list[Candidate] = Field(max_length=40)

    @field_validator("status")
    @staticmethod
    def complete_status(value):
        if set(value) not in (set(TURN_STAGES), LEGACY_TURN_STAGES):
            raise ValueError("missing stage status")
        return value


LegacyOverviewDecision = Literal[
    "kept",
    "sentence_limit",
    "invalid_sentence",
    "unsafe_normalization",
    "invalid_text",
    "addressed_text",
    "answers_request",
    "unsupported_time",
    "unsupported_number",
    "unsupported_character",
    "unsupported_format",
    "unsupported_content",
]


class LegacyOverviewCandidate(StrictModel):
    raw_text: str | None = Field(max_length=MAX_EXCERPT + 1)
    sources: list[Annotated[int, Field(ge=1, le=5)]] | None = Field(
        max_length=3
    )
    decision: LegacyOverviewDecision

    @field_validator("raw_text")
    @staticmethod
    def allowed_text(value):
        if value is not None and legacy_safe_excerpt(value) != value:
            raise ValueError("unsafe overview excerpt")
        return value


OverviewDecision = (
    LegacyOverviewDecision
    | Literal[
        "metadata_fallback",
        "no_confirmed_source",
        "invalid_sources",
        "unsupported_fragment",
        "wrong_language",
        "no_match",
    ]
)


class OverviewCandidate(StrictModel):
    sources: (
        list[Annotated[int, Field(ge=1, le=MAX_OVERVIEW_INPUTS)] | None] | None
    ) = Field(max_length=MAX_DRAFT_SOURCES)
    decision: OverviewDecision

    @model_validator(mode="after")
    def accepted_sources(self):
        if self.decision in {"kept", "metadata_fallback"} and (
            not self.sources or len(self.sources) > 3 or None in self.sources
        ):
            raise ValueError("accepted overview requires valid citations")
        return self


class OverviewStageFields(StrictModel):
    status: Status
    reason: Literal[
        "not_requested",
        "unavailable",
        "invalid_output",
        "no_candidates",
        "all_removed",
        "validated",
        "evidence_unavailable",
    ]
    dataset_ids: list[DatasetID] = Field(max_length=MAX_OVERVIEW_INPUTS)
    input_count: int = Field(ge=0)


class LegacyOverviewStage(OverviewStageFields):
    candidates: list[LegacyOverviewCandidate] = Field(
        max_length=MAX_OVERVIEW_CANDIDATES
    )


class OverviewStage(OverviewStageFields):
    model_calls: ModelCalls = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    timing_ms: dict[
        Literal["overview_metadata", "overview_model", "overview_check"],
        Milliseconds,
    ] = Field(default_factory=dict, exclude_if=lambda value: not value)
    candidates: list[OverviewCandidate] = Field(
        max_length=MAX_OVERVIEW_CANDIDATES
    )
    dataset_cited: list[bool] | None = Field(
        default=None,
        max_length=MAX_OVERVIEW_INPUTS,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def citations_match_datasets(self):
        if self.dataset_cited is not None and len(self.dataset_cited) != len(
            self.dataset_ids
        ):
            raise ValueError("overview citation count does not match inputs")
        return self
