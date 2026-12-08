"""Bound the diagnostic evidence exchanged on a consented private request."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import re
from threading import Lock
from typing import Literal, get_args

STAGE_TRACE_HEADER = "X-Search-Stages-V1"
MAX_STAGE_BYTES = 64 * 1024
MAX_OVERVIEW_RESPONSE_BYTES = 16 * 1024

StageName = Literal[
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
TURN_STAGES = get_args(StageName)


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


current_trace = ContextVar("stage_trace", default=None)


@contextmanager
def capture_stages(enabled):
    trace = StageTrace() if enabled else None
    token = current_trace.set(trace)
    try:
        yield trace
    finally:
        current_trace.reset(token)


def stage_status(name, status):
    trace = current_trace.get()
    if trace is not None:
        trace.mark(name, status)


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

    def __init__(self):
        self.lock = Lock()
        self.status = dict.fromkeys(TURN_STAGES, "skipped")
        self.discarded_catalog_fields = set()
        self.first_recall_failure = None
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

    def record_discarded_catalog_fields(self, fields):
        with self.lock:
            self.discarded_catalog_fields.update(fields)

    def recall_failed(self, name):
        with self.lock:
            self.status[name] = "failed"
            if self.first_recall_failure is None:
                self.first_recall_failure = name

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

    def turn_data(self):
        with self.lock:
            data = {
                "status": self.status,
                "first_recall_failure": self.first_recall_failure,
                **{
                    name: [forms[key] for key in sorted(forms)]
                    for name, forms in self.recall.items()
                },
                "rrf": self.rrf,
                "index_filter": self.index_filter,
                "conditions": self.conditions,
                "rerank": self.rerank,
            }
            if self.discarded_catalog_fields:
                data["discarded_catalog_fields"] = sorted(
                    self.discarded_catalog_fields
                )
            return deepcopy(data)

    def overview_data(self, ids, status):
        reason = self.overview_reason
        if status == "unavailable":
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
        return {
            "status": stage_status,
            "reason": reason,
            "dataset_ids": ids,
            "input_count": self.overview_count,
            "candidates": deepcopy(self.overview),
            "dataset_cited": [
                source in cited for source in range(1, len(ids) + 1)
            ],
        }
