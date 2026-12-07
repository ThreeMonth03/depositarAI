"""Validate bounded stage evidence at the API and trace boundaries."""

from typing import Annotated, Literal

from pydantic import Field, field_validator

from .schemas import StrictModel
from .stages import (
    MAX_EXCERPT,
    MAX_OVERVIEW_CANDIDATES,
    StageName,
    TURN_STAGES,
    safe_excerpt,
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
    parts: dict[Literal["time", "formats", "extensions"], ConditionState] = (
        Field(max_length=3)
    )
    retained: bool


class TurnStages(StrictModel):
    status: dict[StageName, Status]
    first_recall_failure: Literal["bm25", "vector", "index_filter"] | None
    bm25: list[Recall] = Field(max_length=4)
    vector: list[Recall] = Field(max_length=4)
    index_filter: dict[DatasetID, ConditionState] = Field(max_length=160)
    rrf: list[Candidate] = Field(max_length=40)
    conditions: list[ConditionCheck] = Field(max_length=40)
    rerank: list[Candidate] = Field(max_length=40)

    @field_validator("status")
    @staticmethod
    def complete_status(value):
        if set(value) != set(TURN_STAGES):
            raise ValueError("missing stage status")
        return value


OverviewDecision = Literal[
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


class OverviewCandidate(StrictModel):
    raw_text: str | None = Field(max_length=MAX_EXCERPT + 1)
    sources: list[Annotated[int, Field(ge=1, le=5)]] | None = Field(
        max_length=3
    )
    decision: OverviewDecision

    @field_validator("raw_text")
    @staticmethod
    def allowed_text(value):
        if value is not None and safe_excerpt(value) != value:
            raise ValueError("unsafe overview excerpt")
        return value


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
    dataset_ids: list[DatasetID] = Field(max_length=5)
    input_count: int = Field(ge=0)
    candidates: list[OverviewCandidate] = Field(
        max_length=MAX_OVERVIEW_CANDIDATES
    )
