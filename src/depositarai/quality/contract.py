"""Validate ordered quality cases and bind
their unchanged query/expectation data.
"""

import hashlib
import re
from collections.abc import Mapping
from datetime import date
from typing import Any

from depositarai.api.conversation.wire.turn_replies import Reason
from depositarai.api.retrieval.card_fields import bounded_text
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.policy import SHA256_RE
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.conditions.query import validate_conditions
from depositarai.query_text import checked_query
from depositarai.serialization import compact_json

from .topic import normalized_form

OUTCOMES: dict[str, set[Reason]] = {
    "ok": {"none", "catalog_count"},
    "clarification_required": {"missing_topic", "catalog_reference"},
    "rejected": {
        "off_topic",
        "unsafe",
        "distress",
        "file_contents_unavailable",
    },
}
RELEVANCE_VERDICTS = {"relevant", "irrelevant", "undetermined"}
JUDGE_FAILURES = {"invalid_reply", "timeout"}
UNRESOLVED = ("undetermined", *sorted(JUDGE_FAILURES))


def unresolved_counts(counts: Mapping[str, int]) -> dict[str, int]:
    return {f"{name}_count": counts.get(name, 0) for name in UNRESOLVED}


def conditions(value: Any):
    """Use production predicates to compare
    date meaning, not string padding.
    """
    if type(value) is not dict or not {"time", "formats"} <= set(value):
        raise ValueError("condition fields missing")
    # conditions-v1: formats and extensions are null or {mode, include,
    # exclude}; an absent extensions field means null. A legacy format
    # array is refused rather than reread with different semantics.
    groups = {
        name: value.get(name)
        for name in ("formats", "extensions", *CATALOG_FIELDS)
        if value.get(name) is not None
    }
    if value.get("place") is not None or any(
        type(group) is not dict for group in groups.values()
    ):
        raise ValueError("unsupported conditions")
    result = {}
    if value["time"] is not None:
        interval = value["time"]
        if type(interval) is not dict or not {"start", "end"} <= set(interval):
            raise ValueError("time fields missing")
        if set(interval) - {"start", "end", "field", "relation", "endpoints"}:
            raise ValueError("unsupported temporal fields")
        for key, expected in (
            ("field", "data_coverage"),
            ("relation", "overlaps"),
            ("endpoints", "inclusive"),
        ):
            if key in interval and interval[key] != expected:
                raise ValueError("unsupported temporal semantics")
        result["time"] = {key: interval[key] for key in ("start", "end")}
    result.update(groups)
    validate_conditions(result)
    return result


def normalized(value: Any):
    """Compare supported time bounds and format
    groups using production predicates.
    """
    result = validate_conditions(conditions(value))
    for name in ("formats", "extensions", *CATALOG_FIELDS):
        if name in result:
            mode, include, exclude = result[name]
            # "all" over one value means "any"; group order has no meaning.
            result[name] = (
                "any" if len(include) <= 1 else mode,
                tuple(sorted(include)),
                tuple(sorted(exclude)),
            )
    return result


def _validate_outcome(expected: Mapping[str, Any]):
    status = expected.get("status", "ok")
    if (
        type(status) is not str
        or status not in OUTCOMES
        or type(expected.get("reason", "none")) is not str
        or expected.get("reason", "none") not in OUTCOMES[status]
        or (status != "ok" and expected.get("topic_changed"))
    ):
        raise ValueError("invalid outcome")
    conditions(expected)
    if "topic_concepts" in expected:
        _topic_concepts(expected["topic_concepts"], status)
    _relevance_case(expected.get("relevance_case"), status)


def _topic_concepts(value: Any, status: str):
    error = "expected topic_concepts with nonempty forms for a search"
    if status != "ok" or type(value) is not list or not value:
        raise ValueError(error)
    seen = set()
    for forms in value:
        if type(forms) is not list or not forms:
            raise ValueError(error)
        for form in forms:
            if not bounded_text(form, MAX_QUERY_CHARS):
                raise ValueError(error)
            key = normalized_form(form)
            if not key or key in seen:
                raise ValueError(error)
            seen.add(key)


def _relevance_case(value: Any, status: str):
    if value is None:
        return
    if (
        status != "ok"
        or type(value) is not dict
        or set(value) - {"top_five"} != {"category", "examples"}
        or type(value["category"]) is not str
        or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value["category"])
        or type(value["examples"]) is not list
        or not 1 <= len(value["examples"]) <= 8
    ):
        raise ValueError("invalid relevance case")
    if "top_five" in value:
        _validate_top_five(value["top_five"])
    for example in value["examples"]:
        if (
            type(example) is not dict
            or set(example) != {"verdict", "evidence"}
            or type(example["verdict"]) is not str
            or example["verdict"] not in RELEVANCE_VERDICTS
        ):
            raise ValueError("invalid relevance example")
        checked_query(example["evidence"])


def _validate_top_five(value: Any):
    if (
        type(value) is not dict
        or set(value) != {"first_verdict", "minimum_hits"}
        or value["first_verdict"] != "relevant"
        or type(value["minimum_hits"]) is not int
        or not 1 <= value["minimum_hits"] <= 5
    ):
        raise ValueError("invalid top-five expectation")


def _relevance_review(value: Any):
    if value is None:
        return
    if (
        type(value) is not dict
        or set(value) != {"catalog_manifest_sha256", "judgments"}
        or type(value["catalog_manifest_sha256"]) is not str
        or not SHA256_RE.fullmatch(value["catalog_manifest_sha256"])
        or type(value["judgments"]) is not dict
        # A review can cover both lists of up to 20 cards each.
        or len(value["judgments"]) > 40
    ):
        raise ValueError("invalid relevance review")
    for dataset_id, verdict in value["judgments"].items():
        if (
            not bounded_text(dataset_id, 128)
            or not dataset_id
            or type(verdict) is not str
            or verdict not in RELEVANCE_VERDICTS | JUDGE_FAILURES
        ):
            raise ValueError("invalid relevance judgment")


def review_judgments(
    turn: Mapping[str, Any], manifest: str | None
) -> dict[str, str] | None:
    """Read the whole review, returning None for a different catalog."""
    review = turn.get("relevance_review")
    if review is None:
        return {}
    if review["catalog_manifest_sha256"] != manifest:
        return None
    return review["judgments"]


def _case_keys(value: Any, captured: bool):
    keys = {"schema_version", "cases"}
    if not captured or type(value) is not dict or "capture_dates" not in value:
        return keys
    days = value["capture_dates"]
    if (
        type(days) is not list
        or not 1 <= len(days) <= 256
        or any(
            type(day) is not str
            or len(day) != 10
            or date.fromisoformat(day).isoformat() != day
            for day in days
        )
    ):
        raise ValueError("invalid capture dates")
    return keys | {"capture_dates"}


def validate_cases(
    value: Any, *, captured: bool = False, allow_empty: bool = False
) -> dict[str, Any]:
    """Validate the shared ordered case
    contract before inspecting any reply.
    """
    if (
        type(value) is not dict
        or set(value) != _case_keys(value, captured)
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or type(value["cases"]) is not list
        or not (0 if allow_empty else 1) <= len(value["cases"]) <= 32
    ):
        raise ValueError("invalid cases")
    seen = set()
    for case in value["cases"]:
        if (
            type(case) is not dict
            or set(case) != {"id", "turns"}
            or not bounded_text(case["id"], 128)
            or not case["id"]
            or case["id"] in seen
            or type(case["turns"]) is not list
            or not (0 if allow_empty else 1) <= len(case["turns"]) <= 8
        ):
            raise ValueError("invalid case")
        seen.add(case["id"])
        for number, turn in enumerate(case["turns"], 1):
            fields = {"query", "expected"}
            optional_fields = set()
            if captured:
                fields |= {"response", "source_metadata"}
                optional_fields.add("relevance_review")
            if (
                type(turn) is not dict
                or not fields <= set(turn) <= fields | optional_fields
                or type(turn["expected"]) is not dict
            ):
                raise ValueError("invalid turn")
            checked_query(turn["query"])
            expected = turn["expected"]
            required = {"time", "formats", "retain_topic"}
            optional = {
                "extensions",
                *CATALOG_FIELDS,
                "status",
                "reason",
                "topic_changed",
                "topic_concepts",
                "relevance_case",
            }
            if (
                not required <= set(expected) <= required | optional
                or type(expected["retain_topic"]) is not bool
                or (number == 1 and expected["retain_topic"])
                or type(expected.get("topic_changed", False)) is not bool
                or (
                    expected.get("topic_changed")
                    and (number == 1 or expected["retain_topic"])
                )
            ):
                raise ValueError("invalid expectation")
            _validate_outcome(expected)
            _relevance_review(turn.get("relevance_review"))
            if captured and (
                type(turn["response"]) is not dict
                or type(turn["source_metadata"]) is not dict
                or len(turn["source_metadata"]) > 20
            ):
                raise ValueError("invalid capture turn")
    return value


def plan_digest(plan: Mapping[str, Any]) -> str:
    """Bind expectations and query order independently of JSON whitespace."""
    validate_cases(plan)
    return hashlib.sha256(compact_json(plan)).hexdigest()


def question_index(
    run: Mapping[str, Any],
) -> dict[tuple[str, int], dict[str, Any]]:
    """Index the plan fields of each validated turn by case and position."""
    return {
        (case["id"], number): {key: turn[key] for key in ("query", "expected")}
        for case in run["cases"]
        for number, turn in enumerate(case["turns"], 1)
    }


def bind_plan(capture: Mapping[str, Any], plan: Mapping[str, Any]):
    """Reject changed expectations while retaining
    missing turns in the denominator.
    """
    planned = question_index(validate_cases(plan))
    if {case["id"] for case in capture["cases"]} - {
        case["id"] for case in plan["cases"]
    }:
        raise ValueError("unplanned case or turn")
    for key, actual in question_index(capture).items():
        if key not in planned:
            raise ValueError("unplanned case or turn")
        if actual != planned[key]:
            raise ValueError("query or expectation differs from plan")
