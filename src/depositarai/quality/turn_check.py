"""Check one captured turn against its plan and the source metadata."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.api.retrieval.card_fields import (
    bounded_text,
    card_coverage,
    validate_temporal_coverage,
)
from depositarai.catalog.formats import format_labels
from depositarai.conditions.predicates import combine, condition_fields
from depositarai.conditions.query import (
    classify_parts,
    supplemental_formats,
)
from depositarai.environment import is_commit

from .contract import (
    OUTCOMES,
    checked_conditions,
    normalized,
)
from .topic import has_count_answer, text_count, topic_issues


def _source_evidence(source: Mapping[str, Any], expected: Mapping[str, Any]):
    """Project coverage and condition labels from one source document."""
    projected = condition_fields(source)
    coverage = card_coverage(source, projected=projected)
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
    if (
        result.get("status") == "ok"
        and text_count(result)
        and not has_count_answer(result)
    ):
        issues.append("count_answer_missing")
    return issues


def _count_issues(result: Mapping[str, Any], search: Mapping[str, Any]):
    if result.get("reason") != "catalog_count":
        return []
    issues = []
    if search.get("ranking") != "catalog-selection":
        issues.append("count_ranking_invalid")
    if not has_count_answer(result):
        issues.append("count_answer_missing")
    return issues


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
    expected_conditions, expected_normalized = checked_conditions(expected)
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
    found, topic = topic_issues(
        result, state, status, expected, previous_state
    )
    issues.extend(found)
    if type(reply.get("version")) is not int or reply["version"] != number:
        issues.append("session_version_mismatch")
    issues.extend(_state_condition_issues(state, status, expected_normalized))
    revision = result.get("revision")
    if type(revision) is not str or not is_commit(revision):
        issues.append("revision_invalid")
        revision = None
    report["revision"] = revision
    if report["status"] in {
        "clarification_required",
        "rejected",
    } or text_count(result):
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
