"""Compare paired search rankings, giving each conversation one vote."""

from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import chain
from math import comb, fsum, isclose, log2
from random import Random
from statistics import fmean
from typing import Any

from depositarai.api.retrieval.card_fields import separate_copies
from depositarai.api.retrieval.relevance import relevance_cutoff

from .contract import (
    UNRESOLVED,
    plan_digest,
    question_index,
    review_judgments,
    unresolved_counts,
    validate_cases,
)
from .relevance import ranked_ids, relevance_prefix
from .topic import text_count
from .turn_check import check_turn

DISCOUNTS = tuple(1 / log2(rank + 1) for rank in range(1, 11))
IDEAL = tuple(fsum(DISCOUNTS[:n]) for n in range(11))


def _question_id(key: tuple[str, int]) -> dict[str, str | int]:
    return {"case": key[0], "turn": key[1]}


class QuestionMismatchError(ValueError):
    """Report only validated question IDs, never the questions themselves."""

    def __init__(self, differences: Mapping[str, set[tuple[str, int]]]):
        self.details = {
            name: [_question_id(key) for key in sorted(keys)]
            for name, keys in differences.items()
        }
        super().__init__(str(self.details))


def _check_questions(
    baseline: Any, candidate: Any, plan: Mapping[str, Any]
) -> None:
    planned = question_index(validate_cases(plan))
    old = question_index(
        validate_cases(baseline, captured=True, allow_empty=True)
    )
    new = question_index(
        validate_cases(candidate, captured=True, allow_empty=True)
    )
    keys = planned.keys() | old.keys() | new.keys()
    differences = {
        "missing_baseline": keys - old.keys(),
        "missing_candidate": keys - new.keys(),
        "changed_questions": {
            key
            for key in old.keys() & new.keys()
            if old[key] != new[key] or old[key] != planned.get(key)
        },
    }
    if any(differences.values()):
        raise QuestionMismatchError(differences)
    # An extra empty case has no turn ID in the index.
    for run in (baseline, candidate):
        if any(not case["turns"] for case in run["cases"]):
            raise ValueError("empty comparison case")


@dataclass(frozen=True)
class Ranking:
    cards: list[str]
    judgments: dict[str, str]
    visible: set[str]
    reviewed: bool
    stages: Mapping[str, Any]
    cutoff: float | None
    count: int | None

    @property
    def ids(self) -> list[str]:
        return ranked_ids(self.cards)[:10]


def _visible(result: Mapping[str, Any], count: int | None) -> set[str]:
    """Follow the page's primary section before any controls are opened."""
    search = result["search"]
    cards = search["cards"]
    expanded = result.get("comparison_visible_count")
    if expanded is not None and (
        type(expanded) is not int or not 1 <= expanded <= len(cards)
    ):
        raise ValueError("invalid comparison_visible_count")
    limit = len(cards) if count is None else max(count, expanded or 0)
    # The quality contract excludes place filters. Checked cards with
    # unknown conditions go behind the button before copies are grouped.
    primary = (
        (index, card.get("presentation"))
        for index, card in enumerate(cards[:limit])
        if card["condition_status"] in {"match", "not_checked"}
    )
    representatives, _ = separate_copies(primary, set())
    return {cards[index]["dataset_id"] for index in representatives}


def _ranking(turn: Mapping[str, Any], report: Mapping[str, Any]) -> Ranking:
    judgments = review_judgments(turn, report["catalog_manifest_sha256"])
    if judgments is None:
        raise ValueError("review catalog mismatch")
    cards: list[str] = [card["dataset_id"] for card in report["cards"]]
    result = turn["response"]["result"]
    search = result["search"]
    count = relevance_prefix(search, len(cards))
    if count is None and search.get("relevant_count") is not None:
        raise ValueError("invalid relevant_count")
    return Ranking(
        cards,
        judgments,
        _visible(result, count),
        reviewed=turn.get("relevance_review") is not None,
        stages=turn["response"].get("stages") or {},
        cutoff=search.get("rerank_relevance_cutoff"),
        count=count,
    )


def _rankings(
    capture: Mapping[str, Any], manifests: set[str]
) -> dict[tuple[str, int], Ranking]:
    rankings: dict[tuple[str, int], Ranking] = {}
    revisions = set()
    for case in capture["cases"]:
        state = None
        for number, turn in enumerate(case["turns"], 1):
            report, state = check_turn(turn, number, state)
            if set(report["issues"]) - {"duplicate_dataset_id"}:
                raise ValueError("invalid comparison turn")
            revisions.add(report["revision"])
            result = turn["response"]["result"]
            if report["status"] != "ok" or text_count(result):
                continue
            manifests.add(report["catalog_manifest_sha256"])
            rankings[case["id"], number] = _ranking(turn, report)
    if len(revisions) != 1:
        raise ValueError("mixed revisions in capture")
    return rankings


@dataclass(frozen=True)
class Pool:
    verdicts: dict[str, str]
    relevant: set[str]
    unknown: list[str]
    unresolved: Counter[str]


def _pool(before: Ranking, after: Ranking) -> Pool:
    pool = before.judgments.copy()
    for key, verdict in after.judgments.items():
        previous = pool.setdefault(key, verdict)
        if verdict in UNRESOLVED:
            continue
        if previous != verdict and previous not in UNRESOLVED:
            raise ValueError("conflicting judgments")
        pool[key] = verdict
    # A retry can settle relevance without erasing the earlier failure.
    reviews = before.judgments.items() | after.judgments.items()
    ids = dict.fromkeys([*before.cards, *after.cards, *pool])
    return Pool(
        pool,
        {key for key in ids if pool.get(key) == "relevant"},
        [
            key
            for key in ids
            if pool.get(key) not in {"relevant", "irrelevant"}
        ],
        Counter(label for _, label in reviews if label in UNRESOLVED),
    )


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
    visible_loss: bool | None

    def verdict(self) -> str:
        if self.visible_loss or self.upper < -1e-12:
            return "loss"
        if self.visible_loss is None:
            return "inconclusive"
        if self.lower > 1e-12:
            return "win"
        if isclose(self.lower, self.upper, abs_tol=1e-12):
            return "tie"
        return "inconclusive"


def _visibility(
    before: Ranking, after: Ranking, relevant: set[str], unknown: set[str]
) -> tuple[bool | None, set[str]]:
    if before.count is None and after.count is None:
        return False, set()
    old, new = before.visible, after.visible
    # A shared card cannot be the last hit lost.
    if new & relevant or not (old - new) & (relevant | unknown):
        return False, set()
    missing = new & unknown
    if not old & relevant:
        missing |= old & unknown
    return (None if missing else True), missing


def _strong_outcomes(
    before: Ranking, after: Ranking, pool: Pool
) -> dict[str, str]:
    # Even two empty lists need a review to establish that nothing fits.
    if pool.unknown or not (before.reviewed or after.reviewed):
        return {
            "judgment": "unknown",
            "baseline_strong": "unknown",
            "candidate_strong": "unknown",
        }
    relevant = pool.relevant

    def outcome(visible: set[str]) -> str:
        if relevant and not visible & relevant:
            return "false_negative"
        if not relevant and visible:
            return "false_positive"
        return "correct"

    return {
        "judgment": "has_relevant" if relevant else "no_relevant",
        "baseline_strong": outcome(before.visible),
        "candidate_strong": outcome(after.visible),
    }


def _score(
    before: Ranking, after: Ranking, relevant: set[str], unknown: list[str]
) -> tuple[Score, set[str]]:
    first = _gain(before.ids, relevant)
    second = _gain(after.ids, relevant)
    count = len(relevant)
    weights = dict(zip(before.ids, DISCOUNTS))
    gains = dict(zip(after.ids, DISCOUNTS))
    deltas = [gains.get(key, 0.0) - weights.get(key, 0.0) for key in unknown]
    loss, missing = _visibility(before, after, relevant, set(unknown))
    difference = second - first
    score = Score(
        _normalized(first, count),
        _normalized(second, count),
        _normalized(difference, count),
        _extreme(difference, count, deltas, upper=False),
        _extreme(difference, count, deltas, upper=True),
        loss,
    )
    return score, missing


def _mean(scores: Sequence[Score]) -> Score:
    losses = {score.visible_loss for score in scores}
    return Score(
        fmean(score.baseline_ndcg for score in scores),
        fmean(score.candidate_ndcg for score in scores),
        fmean(score.difference for score in scores),
        fmean(score.lower for score in scores),
        fmean(score.upper for score in scores),
        True if True in losses else None if None in losses else False,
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


def _question(
    key: tuple[str, int],
    before: Ranking,
    after: Ranking,
    dataset: str,
) -> dict[str, Any]:
    side, cards = (
        ("baseline", before.cards)
        if dataset in before.cards
        else ("candidate", after.cards)
    )
    return {
        **_question_id(key),
        "capture": side,
        "rank": cards.index(dataset) + 1,
    }


Questions = Iterator[tuple[float, bool, dict[str, Any]]]


def _questions(
    key: tuple[str, int],
    before: Ranking,
    after: Ranking,
    pool: Pool,
    score: Score,
    missing: set[str],
    turns: int,
) -> Questions:
    # Other turns keep their bounds. Each conversation gets one vote,
    # so compare reductions in its mean width across conversations.
    cards = set(before.cards) | set(after.cards)
    width = score.upper - score.lower
    for dataset in pool.unknown:
        if dataset not in cards:
            continue
        remaining = [item for item in pool.unknown if item != dataset]
        widths = []
        for relevant in (pool.relevant, pool.relevant | {dataset}):
            result, _ = _score(before, after, relevant, remaining)
            widths.append(result.upper - result.lower)
        visible = dataset in missing
        if min(widths) < width - 1e-12 or visible:
            reduction = (width - max(widths)) / turns
            yield reduction, visible, _question(key, before, after, dataset)


def _recall_loss(stages: Mapping[str, Any], key: str):
    status = stages.get("status", {})
    if status.get("rrf") != "executed" or "rrf" not in stages:
        return "unknown"
    for branch in ("bm25", "vector"):
        for form in stages.get(branch, ()):
            if any(row["dataset_id"] == key for row in form["candidates"]):
                return "fusion"
    # A skipped vector branch is normal. Failed or incomplete evidence
    # cannot prove that no branch found the dataset.
    if (
        status.get("bm25") == "executed"
        and status.get("vector") in {"executed", "skipped"}
        and all(branch in stages for branch in ("bm25", "vector"))
    ):
        return "not_found"
    return "unknown"


def _first_loss(ranking: Ranking, key: str):
    if key in ranking.visible:
        return "shown"
    if key in ranking.cards:
        if (
            ranking.count is not None
            and ranking.cards.index(key) >= ranking.count
        ):
            return "reranking"
        return "page"
    stages = ranking.stages
    if not any(row["dataset_id"] == key for row in stages.get("rrf", ())):
        return _recall_loss(stages, key)
    return _rank_loss(stages, key, ranking.cutoff)


def _rank_loss(stages: Mapping[str, Any], key: str, cutoff: float | None):
    status = stages.get("status", {}).get("rerank")
    if status == "skipped":
        return "page"
    if status != "executed" or "rerank" not in stages:
        return "unknown"
    # The trace records all the scores, but omits the private cutoff.
    if cutoff is None and stages["rerank"]:
        scores = [row.get("score") for row in stages["rerank"]]
        if all(type(score) in (int, float) for score in scores):
            cutoff = relevance_cutoff(max(scores))
    for row in stages["rerank"]:
        if row["dataset_id"] == key:
            score = row.get("score")
            if score is not None and cutoff is not None and score < cutoff:
                return "reranking"
            return "page"
    return "reranking"


def _sign_test(gains: int, losses: int) -> float:
    # Under equal odds, either tail can be at least this far from a tie.
    changed = gains + losses
    tail = sum(comb(changed, k) for k in range(min(gains, losses) + 1))
    return min(1.0, 2 * tail / 2**changed)


class FirstCards:
    def __init__(self):
        self.ids: dict[str, list[dict[str, str | int]]] = defaultdict(list)
        self.changes: Counter[str] = Counter()

    def record(
        self, key: tuple[str, int], before: Ranking, after: Ranking, pool: Pool
    ) -> None:
        question = _question_id(key)
        if not before.cards:
            self.ids["missing_baseline"].append(question)
        if not after.cards:
            self.ids["missing_candidate"].append(question)
        if not before.cards or not after.cards:
            return
        old, new = before.cards[0], after.cards[0]
        if old in pool.unknown or new in pool.unknown:
            self.ids["unknown"].append(question)
        elif pool.relevant:
            hit = old in pool.relevant, new in pool.relevant
            outcome = {
                (True, True): "both",
                (False, False): "neither",
                (False, True): "gains",
                (True, False): "losses",
            }
            self.ids[outcome[hit]].append(question)
            self.changes[key[0]] += hit[1] - hit[0]

    def report(self) -> dict[str, Any]:
        both = len(self.ids["both"])
        unchanged = both + len(self.ids["neither"])
        gains, losses = len(self.ids["gains"]), len(self.ids["losses"])
        # The sign of the mean is the sign of the net change.
        wins = sum(change > 0 for change in self.changes.values())
        defeats = sum(change < 0 for change in self.changes.values())
        return {
            "baseline": both + losses,
            "candidate": both + gains,
            "compared": unchanged + gains + losses,
            "unchanged": unchanged,
            "votes": wins + defeats,
            "p_value": _sign_test(wins, defeats),
            **{
                name: self.ids[name]
                for name in (
                    "gains",
                    "losses",
                    "missing_baseline",
                    "missing_candidate",
                    "unknown",
                )
            },
        }


def _conversation(
    case: Mapping[str, Any],
    baseline: dict[tuple[str, int], Ranking],
    candidate: dict[tuple[str, int], Ranking],
    totals: dict[str, Counter[str]],
    questions: list[Questions],
    first_cards: FirstCards,
) -> tuple[Score, dict[str, Any]] | None:
    scores = []
    rows = []
    ranked = [
        number
        for number in range(1, len(case["turns"]) + 1)
        if (case["id"], number) in baseline
    ]
    for number in ranked:
        key = case["id"], number
        before, after = baseline[key], candidate[key]
        pool = _pool(before, after)
        first_cards.record(key, before, after, pool)
        score, missing = _score(before, after, pool.relevant, pool.unknown)
        if pool.unknown:
            questions.append(
                _questions(
                    key, before, after, pool, score, missing, len(ranked)
                )
            )
        scores.append(score)
        rows.append(
            {
                "turn": number,
                **asdict(score),
                **unresolved_counts(pool.unresolved),
                **_strong_outcomes(before, after, pool),
                "baseline_first_loss": {
                    key: _first_loss(before, key)
                    for key in sorted(pool.relevant)
                },
                "candidate_first_loss": {
                    key: _first_loss(after, key)
                    for key in sorted(pool.relevant)
                },
                "baseline_top10": _top10(
                    before.ids, pool.verdicts, totals["baseline"]
                ),
                "candidate_top10": _top10(
                    after.ids, pool.verdicts, totals["candidate"]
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


def _strong_matches(cases: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    judgments, baseline, candidate = Counter(), Counter(), Counter()
    changed = []
    for case in cases:
        for row in case["turns"]:
            old, new = row["baseline_strong"], row["candidate_strong"]
            judgments[row["judgment"]] += 1
            baseline[old] += 1
            candidate[new] += 1
            if old != new:
                changed.append(
                    {
                        "case": case["id"],
                        "turn": row["turn"],
                        "baseline": old,
                        "candidate": new,
                    }
                )
    return {
        "unknown": judgments["unknown"],
        "no_relevant": judgments["no_relevant"],
        "has_relevant": judgments["has_relevant"],
        "baseline": {
            key: baseline[key] for key in ("false_positive", "false_negative")
        },
        "candidate": {
            key: candidate[key] for key in ("false_positive", "false_negative")
        },
        "changed": changed,
    }


def compare(
    baseline: Any, candidate: Any, plan: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare two captures of one plan on the same catalog."""
    _check_questions(baseline, candidate, plan)
    manifests: set[str] = set()
    first = _rankings(baseline, manifests)
    second = _rankings(candidate, manifests)
    if first.keys() != second.keys():
        raise ValueError("only one capture has a ranking for a turn")
    if len(manifests) != 1:
        raise ValueError("comparison requires one catalog")
    totals: dict[str, Counter[str]] = {
        "baseline": Counter(),
        "candidate": Counter(),
    }
    scores = []
    cases = []
    questions: list[Questions] = []
    first_cards = FirstCards()
    for case in plan["cases"]:
        result = _conversation(
            case, first, second, totals, questions, first_cards
        )
        if result is not None:
            score, row = result
            scores.append(score)
            cases.append(row)
    if not scores:
        raise ValueError("no rankings to compare")
    mean = _mean(scores)
    verdict = mean.verdict()
    counts = Counter(score.verdict() for score in scores)
    next_judgment = None
    if verdict == "inconclusive":
        _, _, next_judgment = max(
            chain.from_iterable(questions),
            key=lambda item: item[:2],
            default=(0.0, False, None),
        )
    days = [baseline.get("capture_dates"), candidate.get("capture_dates")]
    return {
        "schema_version": 1,
        **(
            {
                "capture_dates": days,
                "different_dates": None
                if None in days
                else days[0] != days[1],
            }
            if any(days)
            else {}
        ),
        "status": "inconclusive" if verdict == "inconclusive" else "compared",
        "plan_sha256": plan_digest(plan),
        "catalog_manifest_sha256": manifests.pop(),
        "cases": cases,
        **asdict(mean),
        "verdict": verdict,
        "next_judgment": next_judgment,
        **(
            {"reason": "no_decisive_card"}
            if verdict == "inconclusive" and next_judgment is None
            else {}
        ),
        "bootstrap_95": _bootstrap(scores),
        "wins": counts["win"],
        "losses": counts["loss"],
        "ties": counts["tie"],
        "inconclusive": counts["inconclusive"],
        "baseline_top10": _coverage(totals["baseline"]),
        "candidate_top10": _coverage(totals["candidate"]),
        "strong_matches": _strong_matches(cases),
        "first_card": first_cards.report(),
    }
