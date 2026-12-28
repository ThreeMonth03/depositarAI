"""Validate bounded stage evidence at the API and trace boundaries."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from depositarai.catalog.choices import CATALOG_FIELDS, CatalogField
from depositarai.catalog.query import (
    MAX_ALTERNATES,
    MAX_BRANCH_HITS,
)
from depositarai.ckan_ids import UUID_PATTERN
from depositarai.reranker.contract import MAX_BATCH_METRICS

from .catalog_limits import MAX_PUBLIC_KEYS, MAX_RETRIEVED
from .schemas import StrictModel
from .stages import (
    ACCEPTED_OVERVIEW,
    MAX_DRAFT_SOURCES,
    MAX_MODEL_CALLS,
    MAX_OVERVIEW_CANDIDATES,
    MAX_OVERVIEW_INPUTS,
    MAX_SENTENCE_SOURCES,
    TURN_STAGES,
    Action,
    ConditionOutcome,
    ModelMetric,
    ModelStage,
    StageName,
)

Status = Literal["executed", "failed", "skipped", "unmeasured"]
DatasetID = Annotated[str, Field(pattern=rf"^{UUID_PATTERN}$")]
Score = Annotated[float, Field(allow_inf_nan=False)]
ConditionState = Literal["match", "outside", "unknown", "not_checked"]
PlanningField = Literal["time", "formats", "extensions", "place", CatalogField]
MAX_FORMS = 1 + MAX_ALTERNATES
# Both branches check two full windows per form before reserving area hits.
MAX_INDEX_CHECKS = 2 * MAX_FORMS * MAX_RETRIEVED + MAX_PUBLIC_KEYS


class Candidate(StrictModel):
    dataset_id: DatasetID
    score: Score | None


class QueryFormCandidates(StrictModel):
    form: int = Field(ge=0, le=MAX_ALTERNATES)
    candidates: list[Candidate] = Field(max_length=MAX_BRANCH_HITS)


class ConditionCheck(StrictModel):
    dataset_id: DatasetID
    state: ConditionState
    parts: dict[PlanningField, ConditionState] = Field(
        max_length=4 + len(CATALOG_FIELDS)
    )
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


PlanningAction = Annotated[Action, Field(strict=False)]
Outcome = Annotated[ConditionOutcome, Field(strict=False)]


class CheckedPlan(StrictModel):
    action: PlanningAction
    fields: list[PlanningField] = Field(max_length=4 + len(CATALOG_FIELDS))


class CommittedState(StrictModel):
    action: PlanningAction
    has_topic: bool
    browse: bool
    outcomes: dict[
        Literal[PlanningField, "unsupported", "unapplied_time"],
        Annotated[list[Outcome], Field(max_length=5)],
    ] = Field(max_length=6 + len(CATALOG_FIELDS))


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
    bm25: list[QueryFormCandidates] = Field(max_length=MAX_FORMS)
    vector: list[QueryFormCandidates] = Field(max_length=MAX_FORMS)
    index_filter: dict[DatasetID, ConditionState] = Field(
        max_length=MAX_INDEX_CHECKS
    )
    rrf: list[Candidate] = Field(max_length=MAX_RETRIEVED)
    conditions: list[ConditionCheck] = Field(max_length=MAX_RETRIEVED)
    rerank: list[Candidate] = Field(max_length=MAX_RETRIEVED)

    @field_validator("status")
    @staticmethod
    def complete_status(value: dict[StageName, Status]):
        if set(value) != set(TURN_STAGES):
            raise ValueError("missing stage status")
        return value


OverviewDecision = Literal[
    "kept",
    "sentence_limit",
    "invalid_text",
    "metadata_fallback",
    "no_confirmed_source",
    "invalid_sources",
    "wrong_language",
    "no_match",
]


class OverviewCandidate(StrictModel):
    sources: (
        list[Annotated[int, Field(ge=1, le=MAX_OVERVIEW_INPUTS)] | None] | None
    ) = Field(max_length=MAX_DRAFT_SOURCES)
    decision: OverviewDecision

    @model_validator(mode="after")
    def accepted_sources(self):
        if self.decision in ACCEPTED_OVERVIEW and (
            not self.sources
            or len(self.sources) > MAX_SENTENCE_SOURCES
            or None in self.sources
        ):
            raise ValueError("accepted overview requires valid citations")
        return self


class OverviewStage(StrictModel):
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
