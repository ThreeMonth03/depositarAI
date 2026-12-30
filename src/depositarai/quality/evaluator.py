"""Evaluate captured responses against a
plan and its source metadata, without IO.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.catalog.bundle import CatalogBundle
from depositarai.serialization import mutable_json

from .contract import (
    UNRESOLVED,
    bind_plan,
    plan_digest,
    validate_cases,
)
from .relevance import evaluate_replay_and_relevance
from .turn_check import check_turn

# The quality report does not assess the full stage rankings. Per-card
# reranker scores are listed as missing unless every captured card has one.
TRACE_LIMITS = [
    "branch_candidates_and_scores",
    "rrf_candidate_order_and_scores",
    "reranker_complete_order",
]
RELEVANCE_EVIDENCE_ISSUES = {
    "reranker_replay_not_measured",
    "relevance_labels_not_measured",
    "relevance_review_incomplete",
    "relevance_top_five_not_measured",
}
EVIDENCE_ISSUES = RELEVANCE_EVIDENCE_ISSUES | {
    "source_metadata_missing",
    "turn_not_captured",
}


class OtherCatalogError(ValueError):
    """The capture names another catalog than the bundle."""


def _with_evidence(turn: Mapping[str, Any], catalog: Mapping[str, Any]):
    """Take the facts of each card from the catalog, not from the capture."""
    keys = turn["source_metadata"]
    evidence = {key: mutable_json(catalog.get(key)) for key in keys}
    return {**turn, "source_metadata": evidence}


def _scored(card: Any):
    score = card.get("rerank_score") if type(card) is dict else None
    return type(score) in (int, float)


def _trace_limits(capture: Mapping[str, Any]):
    cards = []
    for case in capture["cases"]:
        for turn in case["turns"]:
            result = turn.get("response", {}).get("result")
            search = result.get("search") if type(result) is dict else None
            if type(search) is dict and type(search.get("cards")) is list:
                cards.extend(search["cards"])
    scored = bool(cards) and all(_scored(card) for card in cards)
    return TRACE_LIMITS + ([] if scored else ["reranker_scores"])


def _uncaptured_turn(number: int, expected: Mapping[str, Any]):
    report = {"turn": number, "issues": ["turn_not_captured"], "cards": []}
    case = expected.get("relevance_case")
    if case is not None:
        report["relevance"] = {
            "category": case["category"],
            "review_status": "incomplete",
            "reranker_replay": {"status": "not_measured", "missing": ["turn"]},
        }
    return report


def _relevance_summary(reports: Sequence[Mapping[str, Any]]):
    rows = [
        turn
        for case in reports
        for turn in case["turns"]
        if "relevance" in turn
    ]
    if not rows:
        return {}
    evidence_missing = sum(
        bool(
            RELEVANCE_EVIDENCE_ISSUES.intersection(turn["issues"])
            or "turn_not_captured" in turn["issues"]
        )
        for turn in rows
    )
    metrics = [turn["relevance"] for turn in rows]
    return {
        "turn_count": len(rows),
        "evidence_missing_turn_count": evidence_missing,
        "reviewed_turn_count": sum(
            row["review_status"] == "complete" for row in metrics
        ),
        "replay_available_turn_count": sum(
            row.get("reranker_replay", {}).get("status") == "available"
            for row in metrics
        ),
        **{
            key: sum(row.get(key) or 0 for row in metrics)
            for key in (
                "false_negative_count",
                "false_positive_count",
                "judged_count",
                *(f"{name}_count" for name in UNRESOLVED),
                "unreviewed_count",
            )
        },
        "top5_relevant_hit_count": sum(
            row.get("top5", {}).get("relevant_hit_count", 0) for row in metrics
        ),
    }


def _case_report(
    case: Mapping[str, Any],
    planned_case: Mapping[str, Any],
    bundle: CatalogBundle | None,
):
    turns, state, revision, manifest = [], None, None, None
    for number, turn in enumerate(case["turns"], 1):
        if bundle is not None:
            turn = _with_evidence(turn, bundle.condition_metadata)
        report, state = check_turn(turn, number, state)
        catalog = report.get("catalog_manifest_sha256")
        if bundle and catalog not in (None, bundle.manifest_sha256):
            raise OtherCatalogError
        evaluate_replay_and_relevance(turn, report, bundle)
        for key, previous in (
            ("revision", revision),
            ("catalog_manifest_sha256", manifest),
        ):
            current = report.get(key)
            if (
                current is not None
                and previous is not None
                and current != previous
            ):
                report["issues"].append("case_identity_changed")
        revision = revision or report.get("revision")
        manifest = manifest or report.get("catalog_manifest_sha256")
        report["issues"] = sorted(set(report["issues"]))
        turns.append(report)
    turns.extend(
        _uncaptured_turn(number, turn["expected"])
        for number, turn in enumerate(
            planned_case["turns"][len(turns) :], len(turns) + 1
        )
    )
    return {"id": case["id"], "turns": turns}


def evaluate(
    capture: Any,
    plan: Mapping[str, Any] | None = None,
    *,
    bundle: CatalogBundle | None = None,
) -> dict[str, Any]:
    """Report failures and retain planned turns with missing evidence.

    :param bundle: The catalog of the capture, loaded with
        ``retain_display=True``. Without the names of the files, a right
        ranking can look like a wrong one (``passage_sha256``).
    """
    validate_cases(capture, captured=True, allow_empty=plan is not None)
    if plan is not None:
        bind_plan(capture, plan)
    actual_cases = {case["id"]: case for case in capture["cases"]}
    reports = []
    for planned_case in (plan or capture)["cases"]:
        case = actual_cases.get(
            planned_case["id"], {"id": planned_case["id"], "turns": []}
        )
        reports.append(_case_report(case, planned_case, bundle))
    turns = [turn for case in reports for turn in case["turns"]]
    total = len(turns)
    passed = sum(not turn["issues"] for turn in turns)
    failed = sum(bool(set(turn["issues"]) - EVIDENCE_ISSUES) for turn in turns)
    unmeasured = sum(
        bool(EVIDENCE_ISSUES.intersection(turn["issues"])) for turn in turns
    )
    report = {
        "schema_version": 1,
        "status": "failed"
        if failed
        else "incomplete"
        if unmeasured
        else "passed",
        "summary": {
            "case_count": len(reports),
            "turn_count": total,
            "captured_turn_count": sum(
                len(case["turns"]) for case in capture["cases"]
            ),
            "passed_turn_count": passed,
            "failed_turn_count": failed,
            "unmeasured_turn_count": unmeasured,
        },
        "cases": reports,
        "topical_relevance": "not_evaluated",
        "unavailable_trace": _trace_limits(capture),
    }
    relevance = _relevance_summary(reports)
    if relevance:
        report["relevance_summary"] = relevance
        report["topical_relevance"] = (
            "incomplete"
            if relevance["evidence_missing_turn_count"]
            else "evaluated"
        )
    if plan is not None:
        report["plan_sha256"] = plan_digest(plan)
    return report
