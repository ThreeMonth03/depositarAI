"""Check the replay of a ranking, and which cards people found relevant."""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple, TypeVar

from depositarai.api.retrieval.replay import rebuild_replay
from depositarai.api.shared.rerank_replay import (
    REPLAY_FIELDS,
    ReplayCoverageError,
    validate_replay_candidates,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import UnsafeQueryError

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
    topic: str | None,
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
            replay, identifiers, report, bundle, stages=stages, topic=topic
        )
    if missing:
        report["issues"].append("reranker_replay_not_measured")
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
    topic: str | None,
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
            replay,
            identifiers,
            bundle,
            report["revision"],
            stages=stages,
            topic=topic,
        )
    except ReplayCoverageError as error:
        return [error.reason]
    except (TypeError, ValueError, UnsafeQueryError) as error:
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


class ShownCards(NamedTuple):
    """What the page shows of a list before anybody opens anything."""

    # The dataset on whose card each one is found, or None if it is folded.
    found_on: dict[str, str | None]
    # Without a strong card, the whole list is open and says so.
    strong: bool

    @property
    def visible(self) -> set[str]:
        return {key for key, card in self.found_on.items() if key == card}


def shown_cards(result: Mapping[str, Any]) -> ShownCards:
    """Follow result-sections.ts and result-list.tsx of the website."""
    search = result["search"]
    cards = search["cards"]
    count = search.get("relevant_count")
    compared = result.get("comparison_visible_count")
    if (count is not None and search.get("rerank_status") != "applied") or any(
        type(number) is not int or not least <= number <= len(cards)
        for number, least in ((count, 0), (compared, 1))
        if number is not None
    ):
        raise ValueError("invalid count of strong cards")
    limit = len(cards) if count is None else max(count, compared or 0)
    # Quality plans have no place. The page folds unconfirmed conditions.
    strong = [
        card
        for card in cards[:limit]
        if card.get("condition_status") in ("match", "not_checked")
    ]
    first: dict[str, str] = {}
    for card in strong or cards:
        first.setdefault(_copy_group(card), card["dataset_id"])
    return ShownCards(
        {card["dataset_id"]: first.get(_copy_group(card)) for card in cards},
        bool(strong),
    )


def _shown(
    result: Any, identifiers: Sequence[str | None], issues: list[str]
) -> ShownCards | None:
    if identifiers and None not in identifiers:
        try:
            return shown_cards(result)
        except ValueError:
            issues.append("shown_cards_invalid")
    return None


def _copy_group(card: Mapping[str, Any]) -> str:
    presentation = card.get("presentation") or {}
    group = type(presentation) is dict and (
        presentation.get("duplicate_key") or "card " + card["dataset_id"]
    )
    if type(group) is not str:
        raise ValueError("invalid card presentation")
    return group


def _relevance_counts(
    identifiers: Sequence[str | None],
    judgments: Mapping[str, str],
    shown: ShownCards | None,
):
    verdicts = [
        judgments.get(key, "unreviewed") if key is not None else "unreviewed"
        for key in ranked_ids(identifiers)
    ]
    counts = Counter(verdicts)
    top5 = verdicts[:5]
    judged = counts["relevant"] + counts["irrelevant"]
    missed = wrong = None
    if shown is not None and judged:
        relevant = {
            key for key in shown.found_on if judgments.get(key) == "relevant"
        }
        # Copies are one find, so a relevant card stands for all of them.
        missed = sum(shown.found_on[key] not in relevant for key in relevant)
        wrong = shown.strong * sum(
            judgments.get(key) == "irrelevant" for key in shown.visible
        )
    return {
        "false_negative_count": missed,
        "false_positive_count": wrong,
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


def _searched(result: Any):
    """Return the text of the search, or the topic if the capture has none."""
    result = result if type(result) is dict else {}
    text, state = result.get("retrieval_text"), result.get("state")
    if type(text) is dict:
        return text.get("query")
    return state.get("topic") if type(state) is dict else None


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
    about: dict[str, Any] = {}
    if case is None:
        _record_replay_coverage(search, report, identifiers, reply)
        # Without a checked card, a review has nothing to score.
        if turn.get("relevance_review") is None or not report["cards"]:
            return
    else:
        replay = _replay_status(
            search,
            report,
            identifiers,
            bundle,
            stages=reply.get("stages"),
            topic=_searched(result),
        )
        about = {"category": case["category"], "reranker_replay": replay}
    judgments = review_judgments(turn, report.get("catalog_manifest_sha256"))
    shown = _shown(result, identifiers, report["issues"])
    _record_relevance(report, about, identifiers, judgments or {}, shown)
    if case is not None and "top_five" in case:
        report["issues"].extend(
            _top_five_issues(case["top_five"], report["relevance"]["top5"])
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
    about: Mapping[str, Any],
    identifiers: Sequence[str | None],
    judgments: Mapping[str, str],
    shown: ShownCards | None,
):
    metrics = _relevance_counts(identifiers, judgments, shown)
    issues = report["issues"]
    if not metrics["judged_count"]:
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
    report["relevance"] = {
        **about,
        "review_status": "complete" if reviewed else "incomplete",
        **metrics,
        "condition_counts": _relevance_conditions(
            report["cards"], len(identifiers)
        ),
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
