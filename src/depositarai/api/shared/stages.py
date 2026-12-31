"""Bound the diagnostic evidence exchanged on a consented private request."""

from collections.abc import Collection, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from enum import StrEnum
from threading import Lock
from typing import Any, Literal, Protocol, get_args

from depositarai.catalog.query import MAX_BRANCH_HITS

# Request the search decisions for replay. The metrics flag adds timings.
STAGE_TRACE_HEADER = "X-Search-Stages-V1"
STAGE_METRICS_HEADER = "X-Search-Stage-Metrics-V1"
# The answer model checks the subject, plans the search and writes summaries.
# Planning calls appear under model_calls.planner in turn events.
ModelStage = Literal[
    "conversation_second_opinion",
    "conversation_site_section",
    "conversation_plan",
    "conversation_translate",
    "conversation_overview",
    "conversation_catalog_answer",
    "conversation_file_quotes",
    "conversation_choose_agent",
    "conversation_agent",
]
ReplyOutcome = Literal[
    "used",
    "complete_at_limit",
    "cut_at_limit",
    "thinking_only",
    "empty",
    "wrapped",
    "invalid_json",
    "outside_schema",
]
ModelNumber = Literal[
    "prompt_eval_count",
    "prompt_eval_cached_count",
    "eval_count",
    "total_duration",
    "load_duration",
    "prompt_eval_duration",
    "eval_duration",
    "thinking_characters",
    "visible_characters",
]
ModelMetric = Literal[
    ModelNumber,
    ReplyOutcome,
    "empty_stop",
    "length_stop",
    "invalid_output",
]
MAX_MODEL_CALLS = 32
MAX_STAGE_BYTES = 64 * 1024
MAX_OVERVIEW_RESPONSE_BYTES = 16 * 1024
ACCEPTED_OVERVIEW = {"kept", "metadata_fallback"}


def first_dataset_rank(
    rows: Sequence[Mapping[str, Any]], target: str
) -> int | None:
    return next(
        (i for i, row in enumerate(rows, 1) if row["dataset_id"] == target),
        None,
    )


class Action(StrEnum):
    COUNT = "catalog_count"
    NEW_SEARCH = "new_search"
    CONTINUE = "refine"
    ASK_SHOWN_RECORD = "ask_about_identified_record"
    CLARIFY = "clarify"
    REJECT = "reject"


class ConditionOutcome(StrEnum):
    FILTER = "filter"
    RANK_ONLY = "rank_only"
    KEYWORD = "keyword"
    DROPPED_WITH_NOTICE = "dropped_with_notice"
    KEEP_PREVIOUS = "keep_previous"


PlanningStage = Literal["Read", "Propose", "Check", "Commit"]
PLANNING_STAGES = get_args(PlanningStage)
StageName = Literal[
    PlanningStage,
    "index_filter",
    "bm25",
    "vector",
    "rrf",
    "retrieval",
    "conditions",
    "rerank",
    "eligibility",
]
TURN_STAGES = get_args(StageName)
MAX_OVERVIEW_CANDIDATES = 12
MAX_DRAFT_SOURCES = 12
MAX_OVERVIEW_INPUTS = 5
MAX_SENTENCE_SOURCES = 3


current_trace: ContextVar["StageTrace | None"] = ContextVar(
    "stage_trace", default=None
)


@contextmanager
def capture_stages(enabled: bool, *, metrics: bool = False):
    trace = StageTrace(metrics=metrics) if enabled else None
    token = current_trace.set(trace)
    try:
        yield trace
    finally:
        current_trace.reset(token)


def current_explanation():
    """Return the dataset that explain-search follows, if it runs."""
    trace = current_trace.get()
    return trace.explanation if trace else None


def stage_status(name: StageName, status: str):
    trace = current_trace.get()
    if trace is not None:
        trace.mark(name, status)


def record_planning(
    stage: PlanningStage, evidence: list[str] | Action | Mapping[str, Any]
):
    trace = current_trace.get()
    if trace is not None:
        with trace.lock:
            trace.planning[stage] = evidence


def _candidate(identifier: str, score: float | None):
    return {"dataset_id": identifier, "score": score}


def _draft_sources(sources: object):
    if type(sources) is not list:
        return None
    return [
        source
        if type(source) is int and 1 <= source <= MAX_OVERVIEW_INPUTS
        else None
        for source in sources[:MAX_DRAFT_SOURCES]
    ]


def cited_datasets(candidates: Sequence[Mapping[str, Any]], count: int):
    """Mark the input positions cited by accepted overview sentences."""
    cited = {
        source
        for row in candidates
        if row["decision"] in ACCEPTED_OVERVIEW
        for source in row["sources"]
    }
    return [source in cited for source in range(1, count + 1)]


class RankedHit(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def score(self) -> float: ...


@dataclass
class DatasetSearchExplanation:
    """Local evidence for explain-search, excluded from saved records."""

    dataset_id: str
    terms: Sequence[str] = ()
    words: set[str] = field(default_factory=set)
    tail: dict[tuple[str, str], int] = field(default_factory=dict)
    fusion_rank: int | None = None
    filters: Mapping[str, Any] = field(default_factory=dict)
    parts: Mapping[str, str] = field(default_factory=dict)
    withdrawn: bool = False
    version_excluded: bool = False
    # None means that the target never reached the count's candidates.
    counted: bool | None = None
    exact: bool = False
    vector_used: bool = False
    recall_limit: int | None = None
    pool_limit: int | None = None
    pool_rank: int | None = None
    card_rank: int | None = None
    ranking_text: str | None = None

    def record_tail(
        self,
        query: str,
        branch: str,
        hits: Sequence[tuple[str, float]],
        limit: int,
    ):
        for rank, (key, _) in enumerate(hits[limit:], limit + 1):
            if key == self.dataset_id:
                self.tail[query, branch] = rank
                break


class StageTrace:
    """Collect request-local evidence across the event loop and CPU workers."""

    def __init__(self, *, metrics: bool = False):
        self.lock = Lock()
        self.metrics = metrics
        self.explanation: DatasetSearchExplanation | None = None
        self.planning = {}
        self.model_calls = {}
        self.rerank_calls = []
        self.status = dict.fromkeys(TURN_STAGES, "skipped")
        self.first_recall_failure = None
        self.supplemental_failures = 0
        self.recall: dict[str, dict[int, dict[str, Any]]] = {
            "bm25": {},
            "vector": {},
        }
        self.index_filter = {}
        self.rrf: list[dict[str, Any]] = []
        self.conditions = []
        self.rerank: list[dict[str, Any]] = []
        self.overview = []
        self.overview_count = 0
        self.overview_reason = "unavailable"

    def mark(self, name: StageName, status: str):
        with self.lock:
            self.status[name] = status

    def recall_failed(self, name: StageName):
        with self.lock:
            self.status[name] = "failed"
            if self.first_recall_failure is None:
                self.first_recall_failure = name

    def supplemental_recall_failed(self):
        with self.lock:
            self.supplemental_failures += 1

    def recalled(
        self,
        name: StageName,
        form: int,
        hits: Sequence[tuple[str, float]],
        count: int,
    ):
        candidates = [_candidate(*hit) for hit in hits[:MAX_BRANCH_HITS]]
        with self.lock:
            self.recall[name][form] = {"form": form, "candidates": candidates}
            if len(self.recall[name]) == count:
                self.status[name] = "executed"

    def checked_index(self, identifier: str, state: str):
        with self.lock:
            self.index_filter[identifier] = state
            if state == "outside":
                self.status["index_filter"] = "failed"
                if self.first_recall_failure is None:
                    self.first_recall_failure = "index_filter"

    def index_checked(self):
        with self.lock:
            if self.status["index_filter"] == "skipped":
                self.status["index_filter"] = "executed"

    def fused(self, documents: Sequence[RankedHit]):
        self.rrf = [_candidate(item.id, item.score) for item in documents]

    def checked_conditions(
        self,
        ids: Sequence[str],
        states: Mapping[str, str],
        parts: Mapping[str, Mapping[str, str]],
        retained: Collection[str],
    ):
        self.conditions = [
            {
                "dataset_id": identifier,
                "state": states.get(identifier, "not_checked"),
                "parts": parts.get(identifier, {}),
                "retained": identifier in retained,
            }
            for identifier in ids
        ]

    def ranked(
        self, rows: Sequence[Mapping[str, Any]], scores: Mapping[str, float]
    ):
        self.rerank = [
            _candidate(row["dataset_id"], scores.get(row["dataset_id"]))
            for row in rows
        ]

    def overview_input(self, candidates: Sequence[object]):
        self.overview_count = len(candidates)
        self.overview_reason = (
            "no_candidates" if not candidates else "all_removed"
        )

    def overview_candidate(self, sources: object, decision: str):
        if len(self.overview) < MAX_OVERVIEW_CANDIDATES:
            self.overview.append(
                {"sources": _draft_sources(sources), "decision": decision}
            )
        if decision == "kept":
            self.overview_reason = "validated"

    def suppress_overview(self):
        # Preserve the verdicts for drafts that failed sentence validation.
        for row in self.overview:
            if row["decision"] in ACCEPTED_OVERVIEW:
                row["decision"] = "no_confirmed_source"
        if self.overview_reason == "validated":
            self.overview_reason = "all_removed"

    def turn_data(self):
        with self.lock:
            failures = self.supplemental_failures
            return deepcopy(
                {
                    "status": self.status,
                    **({"planning": self.planning} if self.planning else {}),
                    "first_recall_failure": self.first_recall_failure,
                    **(
                        {"supplemental_recall_failures": failures}
                        if failures
                        else {}
                    ),
                    **{
                        name: [forms[key] for key in sorted(forms)]
                        for name, forms in self.recall.items()
                    },
                    "rrf": self.rrf,
                    "index_filter": self.index_filter,
                    "conditions": self.conditions,
                    "rerank": self.rerank,
                    **(
                        {"model_calls": self.model_calls}
                        if self.model_calls
                        else {}
                    ),
                    **(
                        {"rerank_calls": self.rerank_calls}
                        if self.rerank_calls
                        else {}
                    ),
                }
            )

    def overview_data(
        self,
        ids: Sequence[str],
        status: str,
        timing: Mapping[str, float] | None = None,
    ):
        reason = self.overview_reason
        if status == "unavailable":
            # A dataset can be withdrawn after its sentence was accepted.
            self.suppress_overview()
            reason = (
                "invalid_output"
                if reason == "invalid_output"
                else "unavailable"
            )
        elif reason == "unavailable":
            reason = "evidence_unavailable"
        if reason in {"unavailable", "evidence_unavailable"}:
            stage_status = "unmeasured"
        else:
            stage_status = "executed" if status == "ok" else "failed"
        with self.lock:
            calls = deepcopy(self.model_calls)
        phases = {
            key: timing[key]
            for key in (
                "overview_metadata",
                "overview_model",
                "overview_check",
            )
            if self.metrics and timing and key in timing
        }
        return {
            "status": stage_status,
            "reason": reason,
            "dataset_ids": ids,
            "input_count": self.overview_count,
            **({"model_calls": calls} if calls else {}),
            **({"timing_ms": phases} if phases else {}),
            "candidates": deepcopy(self.overview),
            "dataset_cited": cited_datasets(self.overview, len(ids)),
        }
