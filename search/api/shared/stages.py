"""Bound the diagnostic evidence exchanged on a consented private request."""

import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from enum import StrEnum
from threading import Lock
from typing import Literal, get_args

STAGE_TRACE_HEADER = "X-Search-Stages-V1"
STAGE_METRICS_HEADER = "X-Search-Stage-Metrics-V1"
ModelStage = Literal[
    "conversation_second_opinion",
    "conversation_plan",
    "conversation_translate",
    "conversation_overview",
    "conversation_catalog_answer",
]
ModelMetric = Literal[
    "prompt_eval_count",
    "eval_count",
    "total_duration",
    "load_duration",
    "prompt_eval_duration",
    "eval_duration",
    "thinking_characters",
    "visible_characters",
]
MAX_MODEL_CALLS = 32
MAX_STAGE_BYTES = 64 * 1024
MAX_OVERVIEW_RESPONSE_BYTES = 16 * 1024


class Action(StrEnum):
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
    "planning",
    "index_filter",
    "bm25",
    "vector",
    "rrf",
    "retrieval",
    "conditions",
    "rerank",
    "eligibility",
]
TURN_STAGES = tuple(name for name in get_args(StageName) if name != "planning")
LEGACY_TURN_STAGES = {
    "planning",
    *set(TURN_STAGES).difference(PLANNING_STAGES),
}


# Earlier trace events validate excerpts against this fixed vocabulary.
# The redaction marker represents one or more omitted characters.
_FIELD = (
    r"(?<![a-z0-9_-])(?:authorization|(?:set[-_ ]?)?cookie|"
    r"(?:x[-_ ]?)?api[-_ ]?key|private[-_ ]?key|pass(?:word|wd|phrase)?|"
    r"(?:access|refresh|session|id)[-_ ]?token|token|"
    r"(?:client[-_ ]?)?secret|credentials?|email|url|path|"
    r"密碼|憑證|權杖|電子郵件|路徑|網址)[\"']?"
    r"(?:[ \t]*[:=：＝]|[ \t]+is[ \t]+)"
)
_TOKEN = r"[^\s…，。<>()\[\]{}\"']"
_DOUBLE_QUOTED = r'"(?:[^"\\]|\\[\s\S])*(?:"|$)'
_SINGLE_QUOTED = r"'(?:[^'\\]|\\[\s\S])*(?:'|$)"
_SENSITIVE_SPANS = re.compile(
    rf"{_FIELD}[ \t]*(?:{_DOUBLE_QUOTED}|{_SINGLE_QUOTED}|[^\r\n]*)"
    r"|-----BEGIN [A-Z ]*(?:PRIVATE KEY|CERTIFICATE)-----[\s\S]*?"
    r"(?:-----END [A-Z ]*(?:PRIVATE KEY|CERTIFICATE)-----|$)"
    r"|(?<![a-z0-9_-])(?:bearer|basic)\s+[^\s…，。]+"
    r"|(?<![\w+.-])(?:[a-z][a-z0-9+.-]*[:：][/／]{2}|www\.)"
    r"[^\s…，。<>\"']+"
    r'|"(?:[^"\\\r\n]|\\.)*"[@＠][^\s…，。<>\"\']+'
    r"|(?:\"[^\"\r\n]*[@＠/／\\＼][^\"\r\n]*\""
    r"|'[^'\r\n]*[@＠/／\\＼][^'\r\n]*'"
    r"|“[^”\r\n]*[@＠/／\\＼][^”\r\n]*”)"
    rf"|(?<!{_TOKEN}){_TOKEN}*[@＠/／\\＼]{_TOKEN}*"
    r"|(?<![\w.-])(?:[a-z0-9-]+\.)+(?:[a-z]{2,}|[0-9]+)"
    r"(?![\w-])(?::[0-9]+)?",
    re.IGNORECASE,
)
_SAFE_WORDS = re.compile(
    r"(?<![\w-])(?:the|a|an|data|dataset|datasets|files|contains|includes|"
    r"records|covers|coverage|observations|measurements|years|from|to|and|"
    r"of|for|in|CSV|JSON|PDF|XLSX)(?![\w-])"
    r"|資料集|觀測資料|檔案名稱|涵蓋期間|時間範圍|包含|提供|記錄|涵蓋|資料|"
    r"格式|檔案|觀測|年度|範圍|[ ，。,.…]"
)
_REDACTED = "…"
MAX_EXCERPT = 200
MAX_OVERVIEW_CANDIDATES = 12
MAX_DRAFT_SOURCES = 12
MAX_OVERVIEW_INPUTS = 5


def legacy_safe_excerpt(value):
    """Validate the fixed-vocabulary projection in earlier trace events."""
    if type(value) is not str:
        return None
    # Mask before clipping so the start of a sensitive span cannot survive
    # when its identifying punctuation lies beyond the excerpt limit.
    value = _SENSITIVE_SPANS.sub(_REDACTED, value)
    output, end = [], 0
    for match in _SAFE_WORDS.finditer(value[:MAX_EXCERPT]):
        if match.start() > end:
            output.append(_REDACTED)
        output.append(match.group())
        end = match.end()
    if end < len(value):
        output.append(_REDACTED)
    return "".join(output)


current_trace: ContextVar["StageTrace | None"] = ContextVar(
    "stage_trace", default=None
)


@contextmanager
def capture_stages(enabled, *, metrics=False):
    trace = StageTrace(metrics=metrics) if enabled else None
    token = current_trace.set(trace)
    try:
        yield trace
    finally:
        current_trace.reset(token)


def stage_status(name, status):
    trace = current_trace.get()
    if trace is not None:
        trace.mark(name, status)


def record_planning(stage: PlanningStage, evidence):
    trace = current_trace.get()
    if trace is not None:
        with trace.lock:
            trace.planning[stage] = evidence


def measure_model_call(stage: ModelStage, generate, *args, **kwargs):
    trace = current_trace.get()
    if trace is None or not trace.metrics:
        return generate(*args, **kwargs)
    result = {}
    tick = time.perf_counter()
    try:
        result = generate(*args, **kwargs)
        return result
    finally:
        _record_model_call(
            trace, stage, result, (time.perf_counter() - tick) * 1000
        )


def record_model_call(stage: ModelStage, result):
    trace = current_trace.get()
    if trace is not None and trace.metrics:
        _record_model_call(trace, stage, result, None)


def _record_model_call(trace, stage, result, elapsed):
    result = result if isinstance(result, dict) else {}
    counts = {
        key: result[key]
        for key in get_args(ModelMetric)
        if type(result.get(key)) is int and 0 <= result[key] < 2**63
    }
    reported = result.get("model_http_ms")
    if (type(reported) is int or type(reported) is float) and (
        0 <= reported < 2**63
    ):
        counts["model_http_ms"] = reported
    elif elapsed is not None:
        counts["model_http_ms"] = elapsed
    with trace.lock:
        calls = trace.model_calls.setdefault(stage, [])
        if len(calls) < MAX_MODEL_CALLS:
            calls.append(counts)


def _candidate(identifier, score):
    return {"dataset_id": identifier, "score": score}


def _draft_sources(sources):
    if type(sources) is not list:
        return None
    return [
        source
        if type(source) is int and 1 <= source <= MAX_OVERVIEW_INPUTS
        else None
        for source in sources[:MAX_DRAFT_SOURCES]
    ]


class StageTrace:
    """Collect request-local evidence across the event loop and CPU workers."""

    def __init__(self, *, metrics=False):
        self.lock = Lock()
        self.metrics = metrics
        self.planning = {}
        self.model_calls = {}
        self.rerank_calls = []
        self.status = dict.fromkeys(TURN_STAGES, "skipped")
        self.first_recall_failure = None
        self.supplemental_failures = 0
        self.recall = {"bm25": {}, "vector": {}}
        self.index_filter = {}
        self.rrf = []
        self.conditions = []
        self.rerank = []
        self.overview = []
        self.overview_count = 0
        self.overview_reason = "unavailable"

    def mark(self, name, status):
        with self.lock:
            self.status[name] = status

    def recall_failed(self, name):
        with self.lock:
            self.status[name] = "failed"
            if self.first_recall_failure is None:
                self.first_recall_failure = name

    def supplemental_recall_failed(self):
        with self.lock:
            self.supplemental_failures += 1

    def recalled(self, name, form, hits, count):
        candidates = [_candidate(*hit) for hit in hits[:20]]
        with self.lock:
            self.recall[name][form] = {"form": form, "candidates": candidates}
            if len(self.recall[name]) == count:
                self.status[name] = "executed"

    def checked_index(self, identifier, state):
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

    def fused(self, documents):
        self.rrf = [_candidate(item.id, item.score) for item in documents]

    def checked_conditions(self, ids, states, parts, retained):
        self.conditions = [
            {
                "dataset_id": identifier,
                "state": states.get(identifier, "not_checked"),
                "parts": parts.get(identifier, {}),
                "retained": identifier in retained,
            }
            for identifier in ids
        ]

    def ranked(self, rows, scores):
        self.rerank = [
            _candidate(row["dataset_id"], scores.get(row["dataset_id"]))
            for row in rows
        ]

    def overview_input(self, candidates):
        self.overview_count = len(candidates)
        self.overview_reason = (
            "no_candidates" if not candidates else "all_removed"
        )

    def overview_candidate(self, sources, decision):
        if len(self.overview) < MAX_OVERVIEW_CANDIDATES:
            self.overview.append(
                {"sources": _draft_sources(sources), "decision": decision}
            )
        if decision == "kept":
            self.overview_reason = "validated"

    def suppress_overview(self):
        # Preserve the verdicts for drafts that failed sentence validation.
        for row in self.overview:
            if row["decision"] in {"kept", "metadata_fallback"}:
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

    def overview_data(self, ids, status, timing=None):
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
        cited = {
            source
            for row in self.overview
            if row["decision"] in {"kept", "metadata_fallback"}
            for source in row["sources"]
        }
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
            "dataset_cited": [
                source in cited for source in range(1, len(ids) + 1)
            ],
        }
