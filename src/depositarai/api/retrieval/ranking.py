"""Split and join calls to the reranker, and order cards by its scores."""

from collections.abc import Mapping, Sequence
from typing import Any, TypeVar

from depositarai.reranker.contract import MAX_CANDIDATES

# Datasets whose scores differ by less than this count as equal. Measured only
# with depositar's catalog and this reranker, so measure it again for others.
# A 0.30-logit window includes the 0.261 gap between top river matches
# but excludes the 0.484 gap from the last soil match to a place-only card.
RERANK_TIE_GAP = 0.30

Candidate = TypeVar("Candidate")


def ranking_calls(texts: Sequence[str]):
    """Split rows into reranker calls: one query text and at most
    ``MAX_CANDIDATES`` passages each.

    :param texts: the query text that ranks each row (see ranking_queries).
    :return: ``(text, row indices)`` for each call, texts in the order of
        their first row and each text's rows in retrieval order.
    """
    calls = []
    for text in dict.fromkeys(texts):
        group = [i for i, value in enumerate(texts) if value == text]
        calls.extend(
            (text, group[start : start + MAX_CANDIDATES])
            for start in range(0, len(group), MAX_CANDIDATES)
        )
    return calls


def score_order(scores: Sequence[float]):
    """Break equal scores by the original retrieval position."""
    return sorted(range(len(scores)), key=lambda i: (-scores[i], i))


def merged_ranking(
    parts: Sequence[
        tuple[Sequence[int], Sequence[int], Sequence[float] | None]
    ],
    count: int,
):
    """Combine the rankings of disjoint row groups into one.

    The reranker scores each passage on its own, so scores from separate
    calls compare directly.

    :param parts: ``(row indices, order, scores)`` for each call.
    :param count: the number of rows, all covered by the parts.
    :return: the order and per-row scores; a single call from a reranker
        that predates scores keeps its order and returns ``None`` scores.
    :raises ValueError: when separate calls lack scores to compare.
    """
    if len(parts) == 1:
        return parts[0][1:]
    scores = [0.0] * count
    for indices, _, values in parts:
        if values is None:
            raise ValueError("rankings without scores cannot be merged")
        for index, value in zip(indices, values, strict=True):
            scores[index] = value
    return score_order(scores), scores


def score_bands(scores: Mapping[Candidate, float]) -> dict[Candidate, int]:
    """Group scores by distance from the highest score in each band."""
    bands = {}
    best = float("inf")
    band = -1
    for candidate in sorted(scores, key=scores.__getitem__, reverse=True):
        score = scores[candidate]
        if best - score > RERANK_TIE_GAP:
            best = score
            band += 1
        bands[candidate] = band
    return bands


def ordered_rows(rows: Sequence[Mapping[str, Any]], result: Mapping[str, Any]):
    states = result.get("_condition_states", {})
    relevant = result.get("_relevant")
    parts = result.get("_condition_parts", {})
    pinned = result.get("_pinned_first")
    # Use the full scored pool so the bands survive candidate truncation.
    bands = score_bands(result.get("_scores", {}))

    def key(row: Mapping[str, Any]):
        identifier = row["dataset_id"]
        return (
            pinned is not None and identifier != pinned,
            relevant is not None and identifier not in relevant,
            bands.get(identifier, 0),
            parts.get(identifier, {}).get("place") == "unknown",
            states.get(identifier) == "unknown",
        )

    return sorted(rows, key=key)
