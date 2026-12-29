"""Check the replay of a ranking, and which cards people found relevant."""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, TypeVar

from depositarai.catalog.bundle import CatalogBundle
from depositarai.reranker.contract import (
    REPLAY_FIELDS,
    ReplayCoverageError,
    rebuild_replay,
    validate_replay_candidates,
)

from .contract import (
    JUDGE_FAILURES,
    review_judgments,
    unresolved_counts,
)


def _replay_status(
    search: Mapping[str, Any],
    report: dict[str, Any],
    identifiers: Sequence[str | None],
    bundle: CatalogBundle | None,
    *,
    stages: Mapping[str, Any] | None,
):
    replay = search.get("rerank_replay")
    if search.get("rerank_status") != "applied":
        missing = ["applied_reranking"]
    elif replay is None:
        missing = ["replay"]
    elif (
        search.get("revision") != report.get("revision")
        or not report.get("revision")
        or not report.get("catalog_manifest_sha256")
    ):
        missing = ["search_identity"]
    else:
        missing = _replay_input_issues(
            replay, identifiers, report, bundle, stages=stages
        )
    return {
        "status": "not_measured" if missing else "available",
        "missing": missing,
    }


def _replay_input_issues(
    replay: Any,
    identifiers: Sequence[str | None],
    report: dict[str, Any],
    bundle: CatalogBundle | None,
    *,
    stages: Mapping[str, Any] | None,
):
    if type(replay) is not dict:
        return ["invalid_replay"]
    missing = REPLAY_FIELDS - replay.keys()
    if missing:
        return sorted(missing)
    if replay["catalog_manifest_sha256"] != report["catalog_manifest_sha256"]:
        return ["catalog_identity"]
    try:
        rebuild_replay(
            replay, identifiers, bundle, report["revision"], stages=stages
        )
    except ReplayCoverageError as error:
        return [error.reason]
    except (TypeError, ValueError) as error:
        reason = str(error)
        return [
            reason
            if reason
            in {
                "catalog_identity",
                "catalog_dataset",
                "passage_version",
                "passage_sha256",
                "query_text",
                "model_identity",
                "prompt_identity",
            }
            else "invalid_replay"
        ]
    return []


DatasetId = TypeVar("DatasetId", str, str | None)


def ranked_ids(identifiers: Sequence[DatasetId]) -> list[DatasetId]:
    """Keep the first appearance of each dataset in rank order."""
    return list(dict.fromkeys(identifiers))


def _relevance_counts(
    identifiers: Sequence[str | None],
    judgments: Mapping[str, str],
    relevant_count: int | None,
):
    verdicts = [
        judgments.get(key, "unreviewed") if key is not None else "unreviewed"
        for key in ranked_ids(identifiers)
    ]
    if relevant_count is not None:
        relevant_count = len(ranked_ids(identifiers[:relevant_count]))
    counts = Counter(verdicts)
    top5 = verdicts[:5]
    judged = counts["relevant"] + counts["irrelevant"]
    return {
        "false_negative_count": verdicts[relevant_count:].count("relevant")
        if relevant_count is not None and judged
        else None,
        "false_positive_count": verdicts[:relevant_count].count("irrelevant")
        if relevant_count is not None and judged
        else None,
        "judged_count": judged,
        **unresolved_counts(counts),
        "unreviewed_count": counts["unreviewed"],
        "top5": {
            "returned_count": len(top5),
            "judged_count": top5.count("relevant") + top5.count("irrelevant"),
            "relevant_hit_count": top5.count("relevant"),
            "first_verdict": top5[0] if top5 else None,
        },
    }


def _relevance_conditions(rows: Sequence[Mapping[str, Any]], card_count: int):
    counts = Counter(row["condition_status"] for row in rows)
    return {
        **{
            key: counts[key]
            for key in ("match", "unknown", "outside", "not_checked")
        },
        "unavailable": card_count - len(rows),
    }


def relevance_prefix(search: Mapping[str, Any], card_count: int) -> int | None:
    """Return the number of strong cards when the capture supplies it."""
    count = search.get("relevant_count")
    if (
        search.get("rerank_status") == "applied"
        and type(count) is int
        and 0 <= count <= card_count
    ):
        return count
    return None


def evaluate_replay_and_relevance(
    turn: Mapping[str, Any],
    report: dict[str, Any],
    bundle: CatalogBundle | None,
):
    case = turn["expected"].get("relevance_case")
    reply = turn["response"]
    result = reply.get("result")
    search = result.get("search") if type(result) is dict else None
    search = search if type(search) is dict else {}
    cards = search.get("cards")
    cards = cards if type(cards) is list and len(cards) <= 20 else []
    identifiers = [
        card.get("dataset_id") if type(card) is dict else None
        for card in cards
    ]
    identifiers = [key if type(key) is str else None for key in identifiers]
    if case is None:
        _record_replay_coverage(search, report, identifiers, reply)
        return
    judgments = review_judgments(turn, report.get("catalog_manifest_sha256"))
    relevant_count = relevance_prefix(search, len(cards))
    replay = _replay_status(
        search, report, identifiers, bundle, stages=reply.get("stages")
    )
    _record_relevance(
        report, case, replay, identifiers, judgments or {}, relevant_count
    )


def _record_replay_coverage(
    search: Mapping[str, Any],
    report: dict[str, Any],
    identifiers: Sequence[str | None],
    reply: Mapping[str, Any],
):
    replay = search.get("rerank_replay")
    if type(replay) is not dict:
        return
    try:
        validate_replay_candidates(
            replay,
            identifiers,
            search.get("revision"),
            search.get("catalog_manifest_sha256"),
            stages=reply.get("stages"),
        )
    except ReplayCoverageError as error:
        missing = error.reason
    except (TypeError, ValueError):
        # Trace readers validate structure before the quality check.
        return
    else:
        return
    report["issues"].append("reranker_replay_not_measured")
    report["reranker_replay"] = {
        "status": "not_measured",
        "missing": [missing],
    }


def _record_relevance(
    report: dict[str, Any],
    case: Mapping[str, Any],
    replay: Mapping[str, Any],
    identifiers: Sequence[str | None],
    judgments: Mapping[str, str],
    relevant_count: int | None,
):
    metrics = _relevance_counts(identifiers, judgments, relevant_count)
    issues = report["issues"]
    if replay["status"] == "not_measured":
        issues.append("reranker_replay_not_measured")
    if relevant_count is None or not metrics["judged_count"]:
        issues.append("relevance_labels_not_measured")
    reviewed = (
        bool(identifiers)
        and not metrics["unreviewed_count"]
        and not any(metrics[f"{name}_count"] for name in JUDGE_FAILURES)
    )
    if not reviewed:
        issues.append("relevance_review_incomplete")
    if metrics["false_negative_count"] or metrics["false_positive_count"]:
        issues.append("relevance_label_mismatch")
    if "top_five" in case:
        issues.extend(_top_five_issues(case["top_five"], metrics["top5"]))
    report["relevance"] = {
        "category": case["category"],
        "review_status": "complete" if reviewed else "incomplete",
        **metrics,
        "condition_counts": _relevance_conditions(
            report["cards"], len(identifiers)
        ),
        "reranker_replay": replay,
    }


def _top_five_issues(expected: Mapping[str, Any], actual: Mapping[str, Any]):
    issues = []
    first = actual["first_verdict"]
    if first == "irrelevant":
        issues.append("relevance_first_card_mismatch")
    elif first != expected["first_verdict"]:
        issues.append("relevance_top_five_not_measured")
    hits = actual["relevant_hit_count"]
    unknown = actual["returned_count"] - actual["judged_count"]
    if hits + unknown < expected["minimum_hits"] and actual["returned_count"]:
        issues.append("relevance_top_five_below_minimum")
    elif hits < expected["minimum_hits"]:
        issues.append("relevance_top_five_not_measured")
    return issues
