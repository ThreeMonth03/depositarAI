"""Which datasets of a ranked list fit the question."""

from collections.abc import Sequence

# Calibrated 2026-12-13 for reranker revision 828765652b05 on 98 fixed
# development pools judged by models. Fit an absolute floor and a margin
# from the pool's best logit on a half-point grid. Assign pools round robin
# in SHA-256 pool-ID order. On each training split, minimize grade 1/2 misses
# plus grade-0 promotions subject to the baseline grade-0 rate, visible
# anchor coverage and notice constraints. Refit on all development pools
# for serving. All pools come from depositar's catalog. Another catalog or
# another revision of the model needs its own calibration.
CALIBRATED_RELEVANCE_FLOOR = -10.0
RELEVANCE_MARGIN = 8.0


def relevance_cutoff(best_score: float):
    """Return the lowest score of a relevant dataset in this search."""
    return max(CALIBRATED_RELEVANCE_FLOOR, best_score - RELEVANCE_MARGIN)


def valid_relevance_prefix(
    scores: Sequence[float], count: int | None, cutoff: float | None = None
):
    """Check the score bands, allowing one evidence-backed first card."""
    if count is None or not 0 <= count <= len(scores):
        return False
    # An exact lookup can put a low score first without changing it.
    # With cutoff -6 and count 2, [-18, 2] passes but [2, -18] fails.
    relevant, weaker = scores[1:count], scores[count:]
    if count == 0 and cutoff is None:
        # Even the best score of the search was below the floor.
        cutoff = CALIBRATED_RELEVANCE_FLOOR
    if cutoff is not None:
        return all(score >= cutoff for score in relevant) and all(
            score < cutoff for score in weaker
        )
    # Archived and serialized cards can omit the pool's best score. Check
    # the lowest possible cutoff and that one cutoff could separate the bands.
    lowest = relevance_cutoff(max(scores))
    return all(score >= lowest for score in relevant) and (
        not relevant or not weaker or max(weaker) < min(relevant)
    )
