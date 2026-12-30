"""Versioned search and feedback records delivered to stdout best-effort."""

import asyncio
import calendar
import json
import os
import re
import sys
import time
import unicodedata
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from queue import Empty, Full, Queue, ShutDown
from threading import Thread
from typing import Literal, Protocol, TextIO

from pydantic import BaseModel

from depositarai.http_server.request_audit import mark_turn_signal

SCHEMA_VERSION = 1
QUEUE_CAPACITY = 256
# Existing log readers use "bff" for the website server.
EventSource = Literal["api", "bff"]
EVENT_SESSION_HEADER = "X-Depositar-Event-Session"
EVENT_SESSION_PATTERN = re.compile(r"[0-9a-f]{64}")

_EMAIL = re.compile(
    r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+"
    r"(?:\.[a-z0-9-]+)+",
    re.IGNORECASE | re.ASCII,
)
_INTERNATIONAL_EMAIL = re.compile(
    r"(?<![\w.!#$%&'*+/=?^_`{|}~-])[\w.!#$%&'*+/=?^_`{|}~-]+@[\w-]+"
    r"(?:[.。][\w-]+)+"
)
# National IDs and both residence permit formats, including mistyped
# check digits. Keep the same boundaries for all three. The second letter of
# an old permit is A to D, so "in 20240101" stays a date.
_TAIWAN_ID = re.compile(
    r"(?<![a-z0-9])[a-z](?:[ -]*[1289][ -]*|[ ]*[a-d][ ]*)"
    r"(?:[0-9]{8}|"
    # Station A1 is no ID before "2024-01-01" or "2019-2020".
    r"(?!(?:19|20)[0-9]{2}[ -](?:(?:19|20)[0-9]{2}|[0-9]{2}[ -][0-9]{2})\b)"
    r"[0-9](?:[ -]?[0-9]){7})(?![a-z0-9])",
    re.IGNORECASE | re.ASCII,
)
_PHONE = re.compile(
    r"(?<![0-9])(?:"
    r"(?:\+886[ ./-]*(?:\(0\)[ ./-]*)?|0)"
    r"(?:9[0-9]{2}[ ./-]*[0-9]{3}[ ./-]*[0-9]{3}|"
    r"(?:[2-8][0-9]?|80[09]|900)[ ./-]*[0-9]{3,4}[ ./-]*[0-9]{3,4}|"
    r"8[23]6[ ./-]*[0-9]{5})|"
    r"\(09[0-9]{2}\)[ ./-]*[0-9]{3}[ ./-]*[0-9]{3}|"
    r"\(0(?:[2-8][0-9]?|80[09]|900)\)[ ./-]*[0-9]{3,4}[ ./-]*[0-9]{3,4}|"
    r"\(08[23]6\)[ ./-]*[0-9]{5}|"
    r"\+[1-9](?:[ ./()-]*[0-9]){7,14}|"
    r"(?:\([2-9][0-9]{2}\)[ ./-]*|[2-9][0-9]{2}[ ./-])"
    r"[0-9]{3}[ ./-][0-9]{4}"
    r")(?![0-9])"
)


def _is_date(value: str):
    value = value.replace(" ", "")
    if not re.fullmatch(r"[12][0-9]{7}", value):
        return False
    year, month, day = int(value[:4]), int(value[4:6]), int(value[6:])
    return 1 <= month <= 12 and 1 <= day <= calendar.monthrange(year, month)[1]


def _adjacent_dates(text: str, match: re.Match[str]):
    # A landline can start at the day of one date and swallow the next.
    return bool(
        re.match(r"0[1-9] ", match[0])
        and re.search(
            r"[12][0-9]{3}[-/][0-9]{1,2}[-/]$", text[: match.start()]
        )
        and _is_date(match[0][3:])
    )


def _phones(text: str):
    """Try every start, because one number can begin in the match before it."""
    match = _PHONE.search(text)
    while match:
        if not _adjacent_dates(text, match):
            yield match.span()
        match = _PHONE.search(text, match.start() + 1)


def _spans(text: str):
    for match in _EMAIL.finditer(text):
        yield *match.span(), "[EMAIL]"
    for match in _INTERNATIONAL_EMAIL.finditer(text):
        # Keep surrounding Chinese prose for an ASCII address.
        address = match[0]
        plain = _EMAIL.search(address)
        if plain is None or "." in address[plain.end() :]:
            yield *match.span(), "[EMAIL]"
    for match in _TAIWAN_ID.finditer(text):
        yield *match.span(), "[TAIWAN_ID]"
    for span in _phones(text):
        yield *span, "[PHONE]"


def redact(text: str) -> str:
    """Mask contact and Taiwanese ID patterns in the analysis copy."""
    # A pasted address can contain invisible formatting between its letters.
    text = unicodedata.normalize(
        "NFKC", "".join(c for c in text if unicodedata.category(c) != "Cf")
    )
    # Detect on one string. Keep the original dashes outside each match.
    scan = "".join(
        "-" if unicodedata.category(c) == "Pd" or c == "−" else c for c in text
    )
    spans: list[tuple[int, int, str]] = []
    for start, end, label in sorted(_spans(scan)):
        if spans and start < spans[-1][1]:
            left, right, previous = spans[-1]
            if label == "[EMAIL]":
                previous = label
            spans[-1] = left, max(end, right), previous
        else:
            spans.append((start, end, label))
    parts = []
    cursor = 0
    for start, end, label in spans:
        parts.extend((text[cursor:start], label))
        cursor = end
    return "".join(parts) + text[cursor:]


def _analysis(value: object):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: _analysis(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_analysis(item) for item in value]
    return value


class _Plan(Protocol):
    @property
    def action(self) -> str: ...


class _Card(Protocol):
    @property
    def dataset_id(self) -> str: ...


class _Search(Protocol):
    @property
    def applied_conditions(self) -> BaseModel | None: ...

    @property
    def cards(self) -> Sequence[_Card]: ...

    @property
    def relevant_count(self) -> int | None: ...


class _TurnReply(Protocol):
    """The fields both servers read from a turn without importing the API."""

    @property
    def status(self) -> str: ...

    @property
    def reason(self) -> str: ...

    @property
    def log_without_question(self) -> bool: ...

    @property
    def plan(self) -> _Plan | None: ...

    @property
    def search(self) -> _Search | None: ...

    @property
    def warning_codes(self) -> list[str]: ...

    @property
    def timing_ms(self) -> dict[str, float]: ...


@dataclass
class TurnEvent:
    request_id: str
    session_id: str | None
    question: str | None
    # The visitor asked to search anyway after a refusal.
    scope_override: bool = False
    # Set by a reply; without one, nobody has judged the question.
    log_without_question: bool = True
    # False once a reply shows a person in distress, whatever happens next.
    write_event: bool = True
    # Sequence number within this session, independent of the API contract.
    turn_version: int | None = None
    http_status: int | None = 500
    status: str = "error"
    reason: str | None = None
    # Which parts of the search failed or were left out.
    warnings: list[str] = field(default_factory=list)
    # The subject check gives the verdict. The answer model can reconsider it.
    # Only the API knows where the search stopped and why it had no plan.
    scope_verdict: str | None = None
    second_opinion: str | None = None
    stage: str | None = None
    cause: str | None = None
    plan_action: str | None = None
    plan_reason: str | None = None
    applied_conditions: BaseModel | None = None
    dataset_ids: list[str] = field(default_factory=list)
    relevant_count: int | None = None
    has_search: bool = False
    timing_ms: dict[str, float] = field(default_factory=dict)
    duration_ms: float = 0
    model_calls: dict[str, dict[str, int | float | None]] | None = None
    planner_retry_reason: str | None = None

    def returned(self, result: _TurnReply):
        self.status, self.reason = result.status, result.reason
        self.log_without_question = result.log_without_question
        # Even without its words, a request ID leads to the other searches.
        self.write_event = result.reason != "distress"
        self.warnings = result.warning_codes
        for name, code in getattr(result, "_log_codes", {}).items():
            setattr(self, name, code)
        if result.plan is not None:
            self.plan_action, self.plan_reason = (
                result.plan.action,
                getattr(result.plan, "reason", "none"),
            )
        self.has_search = result.search is not None
        if result.search is not None:
            search = result.search
            self.applied_conditions = search.applied_conditions
            self.dataset_ids = [card.dataset_id for card in search.cards]
            self.relevant_count = search.relevant_count
        self.timing_ms = result.timing_ms

    def fields(self, keep_raw: bool):
        conditions = self.applied_conditions
        value = {
            "event": "turn",
            "request_id": self.request_id,
            "session_id": self.session_id,
            "turn_version": self.turn_version,
            "input_kind": "condition_edit"
            if self.question is None
            else "text",
            # Mask private details even when the site also keeps raw text.
            "question_analysis": (
                None
                if self.question is None or self.log_without_question
                else redact(self.question)
            ),
            "scope_override": self.scope_override,
            "scope_verdict": self.scope_verdict,
            "second_opinion": self.second_opinion,
            "scope_outcome": self.scope_outcome(),
            "status": self.status,
            "reason": self.reason,
            "warnings": self.warnings,
            "stage": self.stage,
            "cause": self.cause,
            "http_status": self.http_status,
            "plan_action": self.plan_action,
            "plan_reason": self.plan_reason,
            "applied_conditions": (
                _analysis(conditions.model_dump(mode="json"))
                if conditions is not None and not self.log_without_question
                else None
            ),
            "dataset_ids": self.dataset_ids,
            "relevant_count": self.relevant_count,
            "has_search": self.has_search
            and self.status in {"ok", "degraded"},
            "timing_ms": self.timing_ms,
            "duration_ms": self.duration_ms,
            "model_calls": self.model_calls,
            "planner_retry_reason": self.planner_retry_reason,
        }
        if keep_raw:
            value["question_raw"] = (
                None if self.log_without_question else self.question
            )
        return value

    # The final decision after any advice from the answer model.
    def scope_outcome(self):
        if self.question is None:
            return None
        if self.status == "rejected" and self.reason is not None:
            return {"unsafe": "unsafe", "off_topic": "out_of_scope"}.get(
                self.reason
            )
        if self.status == "ok":
            if self.reason in {
                "catalog_count",
                "catalog_metadata",
                "earlier_search",
                "agent_answer",
            }:
                return self.reason
            return "search"
        return None


OverviewOutcome = Literal["busy", "unavailable", "none", "shown", "cancelled"]


@dataclass
class RefusedTurn:
    """No session or validated message exists at this point."""

    request_id: str
    http_status: int
    reason: str

    def fields(self, _keep_raw: bool):
        return {
            "event": "turn_refused",
            "request_id": self.request_id,
            "http_status": self.http_status,
            "reason": self.reason,
        }


@dataclass
class OverviewEvent:
    request_id: str
    session_id: str
    turn_version: int
    # The website requested an AI summary of the results.
    outcome: OverviewOutcome = "unavailable"
    sentence_counts: dict[str, int] | None = None
    duration_ms: float = 0

    def fields(self, _keep_raw: bool):
        return {
            "event": "overview",
            "request_id": self.request_id,
            "session_id": self.session_id,
            "turn_version": self.turn_version,
            "outcome": self.outcome,
            "sentence_counts": self.sentence_counts,
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True)
class InteractionEvent:
    request_id: str
    session_id: str
    turn_version: int
    action: Literal["result_click", "not_relevant", "helpful", "not_helpful"]
    dataset_id: str | None
    rank: int | None
    previous_action: str | None = None

    def fields(self, _keep_raw: bool):
        fields = {
            "event": (
                "result_click" if self.action == "result_click" else "feedback"
            ),
            "request_id": self.request_id,
            "session_id": self.session_id,
            "turn_version": self.turn_version,
            "action": self.action,
            "dataset_id": self.dataset_id,
            "rank": self.rank,
        }
        if self.previous_action is not None:
            fields["previous_action"] = self.previous_action
        return fields


@contextmanager
def observe_turn(
    sink: "AppEventSink | None",
    request_id: str,
    question: str | None,
    *,
    scope_override: bool = False,
    session_id: str | None = None,
    require_session: bool = False,
):
    """Watch a turn, tell the entry its outcome, and record it.

    Without a sink there is no record. The entry still needs the outcome to
    block visitors who send several unsafe questions.
    """
    # The website starts here after validation and stops before queuing.
    started = time.monotonic()
    event = TurnEvent(request_id, session_id, question, scope_override)
    try:
        yield event
    except asyncio.CancelledError:
        event.status, event.http_status = "cancelled", None
        raise
    finally:
        write_event = event.write_event and (
            not require_session or event.session_id is not None
        )
        if write_event and require_session and event.http_status == 200:
            mark_turn_signal(
                event.question,
                unsafe=event.status == "rejected" and event.reason == "unsafe",
            )
        if write_event and sink is not None:
            event.duration_ms = round((time.monotonic() - started) * 1000, 3)
            sink.submit(event)


class AppEventSink:
    """Hand bounded records to one writer without waiting on stdout."""

    def __init__(
        self,
        source: EventSource,
        *,
        keep_raw: bool = False,
        capacity: int = QUEUE_CAPACITY,
        stream: TextIO | None = None,
    ):
        if capacity < 1:
            raise ValueError("app event capacity must be positive")
        self.source = source
        self.keep_raw = keep_raw
        self.stream = sys.stdout if stream is None else stream
        self.queue = Queue(maxsize=capacity)
        self.dropped = 0
        self.write_failures = 0

    def refused_turn(self, request_id: str, status: int, reason: str):
        self.submit(RefusedTurn(request_id, status, reason))

    def submit(
        self, event: TurnEvent | InteractionEvent | OverviewEvent | RefusedTurn
    ):
        try:
            self.queue.put_nowait((time.time(), event))
        except (Full, ShutDown):
            self.dropped += 1

    def _write(self, timestamp: float, fields: Mapping[str, object]):
        record = {
            "schema_version": SCHEMA_VERSION,
            "source": self.source,
            "timestamp": datetime.fromtimestamp(
                timestamp, timezone.utc
            ).isoformat(timespec="milliseconds"),
            **fields,
        }
        self.stream.write(
            json.dumps(
                record,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n"
        )
        self.stream.flush()

    def _report_drops(self, reported: tuple[int, int]):
        current = (self.dropped, self.write_failures)
        if current != reported:
            try:
                self._write(
                    time.time(),
                    {
                        # The totals start over when this process restarts.
                        "event": "app_event_drops",
                        "app_events_dropped_total": sum(current),
                        "queue_drops_total": current[0],
                        "write_failures_total": current[1],
                    },
                )
            except Exception:  # noqa: BLE001
                # Retry the drop report when the event sink fails.
                return reported
        return current

    def _drain(self):
        reported, report_at = (0, 0), 0
        while True:
            try:
                timestamp, event = self.queue.get(timeout=1)
            except Empty:
                pass
            except ShutDown:
                self._report_drops(reported)
                return
            else:
                try:
                    self._write(timestamp, event.fields(self.keep_raw))
                except Exception:  # noqa: BLE001
                    # Account for event failures and keep draining the queue.
                    self.write_failures += 1
                finally:
                    self.queue.task_done()
            if time.monotonic() >= report_at:
                reported = self._report_drops(reported)
                report_at = time.monotonic() + 1

    @contextmanager
    def running(self):
        writer = Thread(
            target=self._drain, name="depositar-app-events", daemon=True
        )
        try:
            writer.start()
        except RuntimeError:
            self.queue.shutdown()
        try:
            yield
        finally:
            self.queue.shutdown()
            if writer.ident is not None:
                writer.join(timeout=0.2)


def configured_events(source: EventSource):
    enabled = os.environ.get("DEPOSITAR_APP_EVENTS", "1")
    raw = os.environ.get("DEPOSITAR_APP_EVENTS_RAW_TEXT", "0")
    if enabled not in {"0", "1"} or raw not in {"0", "1"}:
        raise ValueError("app event switches must be 0 or 1")
    return (
        AppEventSink(source, keep_raw=raw == "1") if enabled == "1" else None
    )
