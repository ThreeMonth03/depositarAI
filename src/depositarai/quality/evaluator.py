"""Evaluate captured responses against a
plan and its source metadata, without IO.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, TypeVar

from depositarai.api.retrieval.card_fields import (
    bounded_text,
    card_coverage,
    validate_temporal_coverage,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.formats import format_labels
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.conditions.predicates import combine, condition_fields
from depositarai.conditions.query import (
    classify_parts,
    supplemental_formats,
)
from depositarai.reranker.contract import (
    REPLAY_FIELDS,
    ReplayCoverageError,
    rebuild_replay,
    validate_replay_candidates,
)

from .contract import (
    JUDGE_FAILURES,
    OUTCOMES,
    UNRESOLVED,
    bind_plan,
    conditions,
    normalized,
    plan_digest,
    review_judgments,
    unresolved_counts,
    validate_cases,
)
from .topic import matches_concepts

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


def _source_evidence(source: Mapping[str, Any], expected: Mapping[str, Any]):
    """Project coverage and condition labels from one source document."""
    projected = condition_fields(source)
    coverage = card_coverage(source)
    validate_temporal_coverage(coverage)
    parts = (
        classify_parts(
            projected, expected, declared=supplemental_formats(source)
        )
        if expected
        else {}
    )
    source_status = combine(parts.values()) if expected else "not_checked"
    return coverage, source_status, parts


def _card_evidence_issues(
    card: Mapping[str, Any],
    source: Mapping[str, Any],
    coverage: Mapping[str, Any],
    source_status: str,
    parts: Mapping[str, str],
):
    """Compare displayed fields with evidence from one source document."""
    issues = []
    try:
        validate_temporal_coverage(card.get("temporal_coverage"))
    except ValueError:
        issues.append("card_coverage_invalid")
    shown = card.get("temporal_coverage")
    if type(shown) is dict and "source" not in shown:
        # Older captures showed only declared coverage, without a source.
        shown = {**shown, "source": "metadata"}
    if shown != coverage:
        issues.append("coverage_source_mismatch")
    if source_status == "outside":
        issues.append("known_outside_result")
    if card.get("condition_status") != source_status:
        issues.append("condition_label_mismatch")
    if card.get("condition_parts") != parts:
        issues.append("condition_parts_mismatch")
    formats = card.get("resource_formats")
    if type(formats) is not list or any(
        not bounded_text(f, 128) for f in formats
    ):
        issues.append("card_formats_invalid")
    elif {f.strip().upper() for f in formats} != {
        f.strip().upper() for f in format_labels(source, source)
    }:
        issues.append("formats_source_mismatch")
    return issues


def check_card(
    card: Any,
    metadata: Mapping[str, Any],
    expected: Mapping[str, Any],
    rank: int,
):
    issues = []
    if type(card) is not dict:
        return ["card_fields_missing"], None
    identifier = card.get("dataset_id")
    if not bounded_text(identifier, 128) or not identifier:
        return ["dataset_id_invalid"], None
    if type(card.get("rank")) is not int or card["rank"] != rank:
        issues.append("card_rank_invalid")
    if not bounded_text(card.get("title"), 512):
        issues.append("card_title_invalid")
    source = metadata.get(identifier)
    if type(source) is not dict:
        return issues + ["source_metadata_missing"], None
    for field, required in (
        ("resource_formats", True),
        ("resource_declared_formats", False),
    ):
        values = source.get(field)
        if (values is not None or required) and (
            type(values) is not list
            or len(values) > 256
            or any(not bounded_text(value, 128) for value in values)
        ):
            return issues + ["source_metadata_invalid"], None
    try:
        coverage, source_status, parts = _source_evidence(source, expected)
    except (AttributeError, KeyError, TypeError, ValueError):
        return issues + ["source_metadata_invalid"], None
    issues.extend(
        _card_evidence_issues(card, source, coverage, source_status, parts)
    )
    return issues, {
        "rank": rank,
        "dataset_id": identifier,
        "title": card.get("title") if not issues else None,
        "temporal_coverage": coverage,
        "condition_status": source_status,
    }


def _checked_topic(
    state: Mapping[str, Any], status: str | None, expected: Mapping[str, Any]
):
    topic = state.get("topic")
    browse = state.get("browse", False)
    if (
        topic is None
        or not bounded_text(topic, MAX_QUERY_CHARS)
        or type(browse) is not bool
        or (browse and topic)
        or (status == "ok" and not topic and not browse)
    ):
        return None, ["topic_missing"]
    if "topic_concepts" in expected and not matches_concepts(
        topic, expected["topic_concepts"]
    ):
        return topic, ["topic_mismatch"]
    return topic, []


def _text_count(result: Mapping[str, Any]):
    return (
        result.get("reason") == "catalog_count"
        and result.get("search") is None
    )


def _topic_issues(
    result: Mapping[str, Any],
    state: Mapping[str, Any],
    status: str | None,
    expected: Mapping[str, Any],
    previous_state: Mapping[str, Any] | None,
):
    """Check the declared outcome and continuity of the topic."""
    issues = []
    expected_status = expected.get("status", "ok")
    if status != expected_status:
        issues.append("status_mismatch")
    if result.get("reason") != expected.get("reason", "none"):
        issues.append("reason_mismatch")
    if _text_count(result):
        status = None
    topic, problems = _checked_topic(state, status, expected)
    issues.extend(problems)
    previous = previous_state or {}
    previous_topic = previous.get("topic")
    if expected["retain_topic"] and (
        previous_topic is None or topic != previous_topic
    ):
        issues.append("topic_not_retained")
    if expected.get("topic_changed") and (
        previous_topic is None
        or topic == previous_topic
        or (not previous_topic and not previous.get("browse"))
    ):
        issues.append("topic_not_changed")
    return issues, topic


def _state_condition_issues(
    state: Mapping[str, Any],
    status: str | None,
    expected_normalized: Mapping[str, Any],
):
    """Check committed conditions without resolving a new time or topic."""
    issues = []
    try:
        if normalized(state) != expected_normalized:
            issues.append("state_conditions_mismatch")
    except (ValueError, TypeError, KeyError):
        issues.append("state_conditions_invalid")
    if status == "ok" and state.get("unapplied_time") is not None:
        issues.append("unapplied_time_not_evaluated")
    return issues


def _non_search_issues(
    turn: Mapping[str, Any],
    result: Mapping[str, Any],
    state: Mapping[str, Any],
    topic: str | None,
    previous_state: Mapping[str, Any] | None,
):
    """Check that a non-search outcome preserves the committed state."""
    issues = []
    previous = previous_state or {"topic": "", "time": None, "formats": None}
    try:
        if (
            topic != previous["topic"]
            or state.get("browse", False) != previous.get("browse", False)
            or normalized(state) != normalized(previous)
            or state.get("unapplied_time") != previous.get("unapplied_time")
        ):
            issues.append("non_search_state_changed")
    except (ValueError, TypeError, KeyError):
        issues.append("non_search_state_changed")
    if result.get("search") is not None:
        issues.append("unexpected_search")
    if turn["source_metadata"]:
        issues.append("unexpected_source_metadata")
    return issues


def _count_issues(result: Mapping[str, Any], search: Mapping[str, Any]):
    if (
        result.get("reason") == "catalog_count"
        and search.get("ranking") != "catalog-selection"
    ):
        return ["count_ranking_invalid"]
    return []


def _search_identities(search: Mapping[str, Any], revision: str | None):
    """Check that search and catalog identities agree with the turn."""
    issues = []
    identities = {"revision": revision}
    for name, value, length in (
        ("search_revision", search.get("revision"), 40),
        ("catalog_manifest_sha256", search.get("catalog_manifest_sha256"), 64),
    ):
        valid = type(value) is str and re.fullmatch(
            rf"[0-9a-f]{{{length}}}", value
        )
        identities[name] = value if valid else None
        if not valid:
            issues.append(name + "_invalid")
    if identities["revision"] != identities["search_revision"]:
        issues.append("revision_mismatch")
    return identities, issues


def _search_condition_issues(
    search: Mapping[str, Any],
    expected_conditions: Mapping[str, Any],
    expected_normalized: Mapping[str, Any],
):
    """Compare parsed and applied conditions with the declared oracle."""
    issues = []
    for field in ("parsed_conditions", "applied_conditions"):
        actual = search.get(field)
        if (
            field == "applied_conditions"
            and not expected_conditions
            and actual is None
        ):
            continue
        try:
            if normalized(actual) != expected_normalized:
                issues.append(field + "_mismatch")
        except (ValueError, TypeError, KeyError):
            issues.append(field + "_invalid")
    scope = "none"
    if expected_conditions:
        scope = (
            "catalog_selection"
            if search.get("ranking") == "catalog-selection"
            else "index_prefilter"
        )
    if search.get("filter_scope") != scope:
        issues.append("filter_scope_mismatch")
    return issues


def _candidate_evidence(
    search: Mapping[str, Any],
    cards: Sequence[Any],
    turn: Mapping[str, Any],
    expected_conditions: Mapping[str, Any],
    ordered: list[dict[str, Any]],
):
    """Reconcile pool counts and ordered cards with grounded source labels."""
    issues = []
    count = search.get("candidate_count")
    if (
        type(count) is not int
        or not len(cards) <= count <= 20
        or (count > 0 and not cards)
    ):
        issues.append("candidate_count_invalid")
    counts: Any = search.get("condition_counts")
    labels = {"match", "unknown", "outside", "not_checked"}
    counts_valid = (
        type(counts) is dict
        and set(counts) == labels
        and all(type(n) is int and 0 <= n <= 20 for n in counts.values())
        and sum(counts.values()) == count
        and counts["outside"] == 0
        and (not expected_conditions or counts["not_checked"] == 0)
        and (bool(expected_conditions) or counts["not_checked"] == count)
    )
    if not counts_valid:
        issues.append("candidate_condition_counts_invalid")
    identifiers = []
    returned_counts = dict.fromkeys(labels, 0)
    for rank, card in enumerate(cards, 1):
        card_issues, row = check_card(
            card, turn["source_metadata"], expected_conditions, rank
        )
        issues.extend(card_issues)
        if row is not None:
            identifiers.append(row["dataset_id"])
            ordered.append(row)
            returned_counts[row["condition_status"]] += 1
    if len(set(identifiers)) != len(identifiers):
        issues.append("duplicate_dataset_id")
    if counts_valid and any(
        returned_counts[label] > counts[label] for label in labels
    ):
        issues.append("candidate_condition_counts_underreported")
    return count, counts, returned_counts, issues


def _ranking_issues(
    search: Mapping[str, Any],
    cards: Sequence[Any],
    count: Any,
    counts: Any,
    returned_counts: Mapping[str, int],
    report: dict[str, Any],
):
    """Record ranking and unknown availability without relevance judgments."""
    issues = []
    ranking, rerank_status = search.get("ranking"), search.get("rerank_status")
    if type(rerank_status) is not str or rerank_status not in {
        "applied",
        "disabled",
        "not_run",
        "fallback",
    }:
        issues.append("rerank_status_invalid")
        rerank_status = None
    expected_ranking = (
        "nvidia-rerank"
        if rerank_status == "applied"
        else "opensearch-haystack-rrf"
    )
    if ranking == "catalog-selection" and rerank_status == "not_run":
        expected_ranking = ranking
    if ranking != expected_ranking:
        issues.append("ranking_status_mismatch")
        ranking = None
    warnings = search.get("warnings")
    unknown = returned_counts["unknown"]
    if type(warnings) is not list or any(
        not bounded_text(w, 128) for w in warnings
    ):
        issues.append("warnings_invalid")
    elif (
        unknown or (type(counts) is dict and counts.get("unknown", 0))
    ) and "unknown_condition_results_retained" not in warnings:
        issues.append("unknown_warning_missing")
    report.update(
        candidate_count=count
        if type(count) is int and 0 <= count <= 20
        else None,
        ranking=ranking,
        rerank_status=rerank_status,
        information_availability={
            "returned_count": len(cards),
            "unknown_condition_count": unknown,
            "unknown_condition_fraction": unknown / len(cards)
            if cards
            else None,
        },
    )
    return issues


def check_turn(
    turn: Mapping[str, Any],
    number: int,
    previous_state: Mapping[str, Any] | None,
):
    expected = turn["expected"]
    expected_conditions = conditions(expected)
    expected_normalized = normalized(expected)
    reply = turn["response"]
    issues, ordered = [], []
    report = {"turn": number, "issues": issues, "cards": ordered}
    result = reply.get("result")
    if type(result) is not dict or type(result.get("state")) is not dict:
        issues.append("response_fields_missing")
        return report, previous_state
    state = result["state"]
    status = result.get("status")
    report["status"] = (
        status if type(status) is str and status in OUTCOMES else None
    )
    if result.get("reason") == "catalog_count":
        report["reason"] = "catalog_count"
    topic_issues, topic = _topic_issues(
        result, state, status, expected, previous_state
    )
    issues.extend(topic_issues)
    if type(reply.get("version")) is not int or reply["version"] != number:
        issues.append("session_version_mismatch")
    issues.extend(_state_condition_issues(state, status, expected_normalized))
    revision = result.get("revision")
    if type(revision) is not str or not re.fullmatch(
        r"[0-9a-f]{40}", revision
    ):
        issues.append("revision_invalid")
        revision = None
    report["revision"] = revision
    if report["status"] in {
        "clarification_required",
        "rejected",
    } or _text_count(result):
        issues.extend(
            _non_search_issues(turn, result, state, topic, previous_state)
        )
        report["issues"] = sorted(set(issues))
        return report, previous_state
    search = result.get("search")
    if (
        status != "ok"
        or type(search) is not dict
        or search.get("status") != "ok"
    ):
        issues.append("search_not_ok")
        return report, previous_state
    issues.extend(_count_issues(result, search))
    identities, identity_issues = _search_identities(search, revision)
    issues.extend(identity_issues)
    report.update(identities)
    cards = search.get("cards")
    if type(cards) is not list or len(cards) > 20:
        issues.append("cards_invalid")
        return report, state
    issues.extend(
        _search_condition_issues(
            search, expected_conditions, expected_normalized
        )
    )
    count, counts, returned_counts, candidate_issues = _candidate_evidence(
        search, cards, turn, expected_conditions, ordered
    )
    issues.extend(candidate_issues)
    issues.extend(
        _ranking_issues(search, cards, count, counts, returned_counts, report)
    )
    report["issues"] = sorted(set(issues))
    return report, state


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


def _evaluate_replay_and_relevance(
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
            row["reranker_replay"]["status"] == "available" for row in metrics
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
        report, state = check_turn(turn, number, state)
        _evaluate_replay_and_relevance(turn, report, bundle)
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
    """Report failures and retain planned turns with missing evidence."""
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
