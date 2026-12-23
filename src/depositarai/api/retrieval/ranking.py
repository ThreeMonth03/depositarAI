"""Order cards within relevance bands using verified condition evidence."""

from collections.abc import Mapping
from typing import TypeVar

# A 0.30-logit window includes the 0.261 gap between the top river scores
# in #1052's English trace and excludes the 0.484 gap from the last soil
# match to the place-only card.
RERANK_TIE_GAP = 0.30

Candidate = TypeVar("Candidate")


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


def ordered_rows(rows, result):
    states = result.get("_condition_states", {})
    relevant = result.get("_relevant")
    parts = result.get("_condition_parts", {})
    pinned = result.get("_pinned_first")
    # Use the full scored pool so the bands survive candidate truncation.
    bands = score_bands(result.get("_scores", {}))

    def key(row):
        identifier = row["dataset_id"]
        return (
            pinned is not None and identifier != pinned,
            relevant is not None and identifier not in relevant,
            bands.get(identifier, 0),
            parts.get(identifier, {}).get("place") == "unknown",
            states.get(identifier) == "unknown",
        )

    return sorted(rows, key=key)
