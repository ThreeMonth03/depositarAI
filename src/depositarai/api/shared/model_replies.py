"""Measure the calls of a model, and say why a reply was of no use."""

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any, get_args

from depositarai.http_server.request_audit import log_diagnostic
from depositarai.ollama import MAX_VISIBLE_CHARS
from depositarai.serialization import strict_json

from .json_schema import matches_schema
from .model_slots import current_model_slots
from .stages import (
    MAX_MODEL_CALLS,
    ModelNumber,
    ModelStage,
    ReplyOutcome,
    current_trace,
)

LOGGER = logging.getLogger(__name__)


def measure_model_call(
    stage: ModelStage,
    generate: Callable[..., dict[str, Any]],
    prompt: str,
    query: str,
    schema: Mapping[str, Any],
    **kwargs: object,
):
    result: Mapping[str, Any] = {}
    tick = time.perf_counter()
    try:
        result = generate(prompt, query, schema, **kwargs)
        return result
    finally:
        record_model_call(
            stage, result, schema, (time.perf_counter() - tick) * 1000
        )


def _fenced_json(text: str) -> str:
    opening, _, rest = text.strip().partition("\n")
    body, _, closing = rest.rpartition("\n")
    if (
        opening.strip().lower() in {"```", "```json"}
        and closing.strip() == "```"
    ):
        return body
    return ""


def _fits(text: str, schema: Mapping[str, Any]) -> bool:
    try:
        return matches_schema(strict_json(text.encode()), schema)
    except (ValueError, RecursionError, LookupError, TypeError):
        return False


def _json_outcome(text: str, schema: Mapping[str, Any]) -> ReplyOutcome:
    try:
        value = strict_json(text.encode())
    except (ValueError, RecursionError):
        if _fits(_fenced_json(text), schema):
            return "wrapped"
        return "invalid_json"
    try:
        if matches_schema(value, schema):
            return "used"
    except (RecursionError, LookupError, TypeError):
        return "outside_schema"
    if isinstance(value, str) and _fits(value, schema):
        return "wrapped"
    return "outside_schema"


def _reply_outcome(
    result: Mapping[str, Any], schema: Mapping[str, Any]
) -> ReplyOutcome | None:
    status = result.get("status")
    if status == "ok":
        return _json_outcome(result["visible_output"], schema)
    if status != "incomplete":
        return None
    text = result["visible_output"]
    if result.get("done_reason") == "length":
        # The client retains only a prefix of an oversized reply.
        size = result.get("visible_characters", len(text))
        if (
            result.get("done") is True
            and size <= MAX_VISIBLE_CHARS
            and _fits(text, schema)
        ):
            return "complete_at_limit"
        return "cut_at_limit"
    if result.get("done_reason") == "stop" and not text.strip():
        return (
            "thinking_only" if result.get("thinking_characters") else "empty"
        )
    return None


_FAILURES = {
    "complete_at_limit": "length_stop",
    "cut_at_limit": "length_stop",
    "thinking_only": "empty_stop",
    "empty": "empty_stop",
    "wrapped": "invalid_output",
    "invalid_json": "invalid_output",
    "outside_schema": "invalid_output",
}


def record_model_call(
    stage: ModelStage,
    result: Mapping[str, Any],
    schema: Mapping[str, Any],
    elapsed: float | None = None,
) -> ReplyOutcome | None:
    """Record the outcome once and return it even without a trace."""
    result = result if isinstance(result, dict) else {}
    outcome = _reply_outcome(result, schema)
    if outcome and (slots := current_model_slots.get()) is not None:
        slots.record_reply(stage, outcome)
    reason = _FAILURES.get(outcome) if outcome else None
    if stage == "conversation_plan" and outcome == "complete_at_limit":
        reason = None
    if reason:
        log_diagnostic(
            LOGGER, "model_reply_failed", stage=stage, reason=reason
        )
    trace = current_trace.get()
    if trace is None or not trace.metrics:
        return outcome
    counts = _model_counts(result, elapsed)
    if outcome:
        counts[outcome] = 1
    if reason:
        counts[reason] = 1
    with trace.lock:
        calls = trace.model_calls.setdefault(stage, [])
        if len(calls) < MAX_MODEL_CALLS:
            calls.append(counts)
    return outcome


def _model_counts(result: Mapping[str, Any], elapsed: float | None):
    counts = {
        key: result[key]
        for key in get_args(ModelNumber)
        if type(result.get(key)) is int and 0 <= result[key] < 2**63
    }
    reported = result.get("model_http_ms")
    if (type(reported) is int or type(reported) is float) and (
        0 <= reported < 2**63
    ):
        counts["model_http_ms"] = reported
    elif elapsed is not None:
        counts["model_http_ms"] = elapsed
    return counts
