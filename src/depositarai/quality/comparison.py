"""Compare paired search rankings, giving each conversation one vote."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from math import fsum, isclose, log2
from random import Random
from statistics import fmean
from typing import Any

from .contract import bind_plan, plan_digest, review_judgments, validate_cases
from .evaluator import check_turn, ranked_ids

DISCOUNTS = tuple(1 / log2(rank + 1) for rank in range(1, 11))
IDEAL = tuple(fsum(DISCOUNTS[:n]) for n in range(11))


@dataclass(frozen=True)
class Ranking:
    ids: list[str]
    judgments: dict[str, str]


def _rankings(
    capture: Any, plan: Mapping[str, Any], manifests: set[str]
) -> dict[tuple[str, int], Ranking]:
    validate_cases(capture, captured=True)
    bind_plan(capture, plan)
    rankings: dict[tuple[str, int], Ranking] = {}
    revisions = set()
    for case in capture["cases"]:
        state = None
        for number, turn in enumerate(case["turns"], 1):
            report, state = check_turn(turn, number, state)
            if set(report["issues"]) - {"duplicate_dataset_id"}:
                raise ValueError("invalid comparison turn")
            revisions.add(report["revision"])
            if report["status"] != "ok":
                continue
            manifest = report["catalog_manifest_sha256"]
            manifests.add(manifest)
            judgments = review_judgments(turn, manifest)
            if judgments is None:
                raise ValueError("review catalog mismatch")
            cards: list[str] = [card["dataset_id"] for card in report["cards"]]
            ids = ranked_ids(cards)
            rankings[case["id"], number] = Ranking(ids[:10], judgments)
    if len(revisions) != 1:
        raise ValueError("mixed revisions in capture")
    return rankings


def _pool(before: Ranking, after: Ranking) -> dict[str, str]:
    pool = before.judgments.copy()
    for key, verdict in after.judgments.items():
        if pool.setdefault(key, verdict) != verdict:
            raise ValueError("conflicting judgments")
    return pool


def _gain(ids: list[str], relevant: set[str]) -> float:
    return fsum(
        weight for key, weight in zip(ids, DISCOUNTS) if key in relevant
    )


def _normalized(gain: float, relevant: int) -> float:
    ideal = IDEAL[min(relevant, 10)]
    return gain / ideal if ideal else 0.0


def _extreme(
    difference: float, relevant: int, changes: list[float], *, upper: bool
) -> float:
    # For each possible number of newly relevant datasets, the ideal is
    # fixed. The largest (or smallest) rank differences give the extreme.
    totals = sorted(changes, reverse=upper)
    values = [
        _normalized(fsum([difference, *totals[:n]]), relevant + n)
        for n in range(len(totals) + 1)
    ]
    return max(values) if upper else min(values)


@dataclass(frozen=True)
class Score:
    baseline_ndcg: float
    candidate_ndcg: float
    difference: float
    lower: float
    upper: float

    def verdict(self) -> str:
        if self.lower > 1e-12:
            return "win"
        if self.upper < -1e-12:
            return "loss"
        if isclose(self.lower, self.upper, abs_tol=1e-12):
            return "tie"
        return "inconclusive"


def _score(before: Ranking, after: Ranking, pool: dict[str, str]) -> Score:
    relevant = {key for key, value in pool.items() if value == "relevant"}
    first = _gain(before.ids, relevant)
    second = _gain(after.ids, relevant)
    count = len(relevant)
    weights = dict(zip(before.ids, DISCOUNTS))
    gains = dict(zip(after.ids, DISCOUNTS))
    changes = [
        gains.get(key, 0.0) - weights.get(key, 0.0)
        for key in weights.keys() | gains.keys() | pool.keys()
        if pool.get(key) not in {"relevant", "irrelevant"}
    ]
    difference = second - first
    return Score(
        _normalized(first, count),
        _normalized(second, count),
        _normalized(difference, count),
        _extreme(difference, count, changes, upper=False),
        _extreme(difference, count, changes, upper=True),
    )


def _mean(scores: Sequence[Score]) -> Score:
    return Score(
        fmean(score.baseline_ndcg for score in scores),
        fmean(score.candidate_ndcg for score in scores),
        fmean(score.difference for score in scores),
        fmean(score.lower for score in scores),
        fmean(score.upper for score in scores),
    )


def _bootstrap(scores: Sequence[Score]) -> list[float] | None:
    if len(scores) < 2:
        return None
    rng = Random(0)
    differences = [score.difference for score in scores]
    samples = sorted(
        fmean(rng.choices(differences, k=len(scores))) for _ in range(2000)
    )
    return [samples[50], samples[1949]]


def _coverage(counts: Counter[str]) -> dict[str, int | float | None]:
    returned = counts["returned"]
    missing = counts["unjudged"]
    return {
        "returned": returned,
        "unjudged": missing,
        "unjudged_fraction": missing / returned if returned else None,
    }


def _top10(
    ids: list[str], pool: Mapping[str, str], totals: Counter[str]
) -> dict[str, int | float | None]:
    missing = sum(
        pool.get(key) not in {"relevant", "irrelevant"} for key in ids
    )
    counts = Counter(returned=len(ids), unjudged=missing)
    totals.update(counts)
    return _coverage(counts)


def _conversation(
    case: Mapping[str, Any],
    baseline: dict[tuple[str, int], Ranking],
    candidate: dict[tuple[str, int], Ranking],
    totals: dict[str, Counter[str]],
) -> tuple[Score, dict[str, Any]] | None:
    scores = []
    rows = []
    for number, turn in enumerate(case["turns"], 1):
        if turn["expected"].get("status", "ok") != "ok":
            continue
        key = case["id"], number
        before, after = baseline[key], candidate[key]
        pool = _pool(before, after)
        score = _score(before, after, pool)
        scores.append(score)
        rows.append(
            {
                "turn": number,
                **asdict(score),
                "baseline_top10": _top10(before.ids, pool, totals["baseline"]),
                "candidate_top10": _top10(
                    after.ids, pool, totals["candidate"]
                ),
            }
        )
    if not scores:
        return None
    mean = _mean(scores)
    return mean, {
        "id": case["id"],
        "turns": rows,
        **asdict(mean),
        "verdict": mean.verdict(),
    }


def compare(
    baseline: Any, candidate: Any, plan: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare two captures of one plan on the same catalog."""
    manifests: set[str] = set()
    first = _rankings(baseline, plan, manifests)
    second = _rankings(candidate, plan, manifests)
    if len(manifests) != 1:
        raise ValueError("comparison requires one catalog")
    totals: dict[str, Counter[str]] = {
        "baseline": Counter(),
        "candidate": Counter(),
    }
    scores = []
    cases = []
    for case in plan["cases"]:
        result = _conversation(case, first, second, totals)
        if result is not None:
            score, row = result
            scores.append(score)
            cases.append(row)
    if not scores:
        raise ValueError("no rankings to compare")
    mean = _mean(scores)
    verdict = mean.verdict()
    counts = Counter(score.verdict() for score in scores)
    return {
        "schema_version": 1,
        "status": "inconclusive" if verdict == "inconclusive" else "compared",
        "plan_sha256": plan_digest(plan),
        "catalog_manifest_sha256": manifests.pop(),
        "cases": cases,
        **asdict(mean),
        "verdict": verdict,
        "bootstrap_95": _bootstrap(scores),
        "wins": counts["win"],
        "losses": counts["loss"],
        "ties": counts["tie"],
        "inconclusive": counts["inconclusive"],
        "baseline_top10": _coverage(totals["baseline"]),
        "candidate_top10": _coverage(totals["candidate"]),
    }
