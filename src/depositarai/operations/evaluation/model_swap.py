"""Compare private recordings, two reranker or three language starts per image.

PYTHONPATH=src python -m depositarai.operations.evaluation.model_swap \
    old1.jsonl old2.jsonl old3.jsonl new1.jsonl new2.jsonl new3.jsonl

The first half of the runs uses the serving image, the rest the candidate.
old_differs means the serving image gave different answers across its runs.
new_differs means a candidate run differed from the serving image.
Each candidate run must give each question an answer that the serving image
has given. A second try of the planner is only another wording.

Use invented cases only. Each file has a Start line followed by Case lines
in execution order. Requests are the exact UTF-8 bodies sent to the model.
Dates are UTC capture days, not dates read from the model.
Cache hits are separate. Keep replies, prompts and decisions private.
For free text, record all choices and citations in decision. Without a
decision the text itself must recur. A reranker needs two starts per image.
"""

import argparse
import math
import sys
from collections.abc import Collection, Sequence
from datetime import date
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path
from typing import Annotated, Any, cast

from pydantic import AfterValidator, Field, ValidationError

from depositarai.api.retrieval.relevance import relevance_cutoff
from depositarai.api.shared.schemas import StrictModel
from depositarai.reranker.contract import validate_request
from depositarai.serialization import compact_json, strict_json

Digest = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Identifier = Annotated[str, Field(pattern="^[a-zA-Z0-9_-]{1,96}$")]
SCORE_LIMIT = Decimal("0.001")


def _calendar_day(value: str):
    if len(value) != 10 or date.fromisoformat(value).isoformat() != value:
        raise ValueError("invalid capture date")
    return value


CaptureDate = Annotated[str, AfterValidator(_calendar_day)]


class Start(StrictModel):
    image_digest: Digest
    model_digest: Digest
    start_id: Identifier
    request_count: int = Field(ge=0)
    capture_date: CaptureDate | None = None


class Reply(StrictModel):
    text: str


class Ranking(StrictModel):
    scores: dict[Identifier, int | float]
    order: list[Identifier]
    shown: list[Identifier]

    def complete(self, requests: list[str]):
        try:
            count = 0
            for body in requests:
                request = strict_json(body.encode())
                passages = cast(list[str], validate_request(request)[1])
                count += len(passages)
        except (ValueError, RecursionError):
            return False
        return (
            bool(self.shown)
            and count == len(self.scores)
            and len(self.shown) == len(set(self.shown))
            and set(self.shown) <= self.scores.keys()
            and len(self.order) == len(self.scores)
            and set(self.order) == self.scores.keys()
            and all(map(math.isfinite, self.scores.values()))
            and all(
                self.scores[a] >= self.scores[b]
                for a, b in zip(self.order, self.order[1:])
            )
        )

    def relevant(self, keys: Collection[str] | None = None):
        cutoff = relevance_cutoff(max(self.scores.values()))
        return [
            key
            for key in (self.shown if keys is None else keys)
            if self.scores[key] >= cutoff
        ]


class Case(StrictModel):
    capture_date: CaptureDate | None = None
    case_id: Identifier
    case_digest: Digest
    requests: list[str]
    cache_hits: int = Field(default=0, ge=0)
    failed: bool = False
    # Nobody could read the first reply, so the planner asked once more.
    unreadable: bool = False
    # For a person who reads the changes. They decide nothing here, because an
    # answer that an earlier start gave stays allowed.
    refused: bool | None = None
    correct: bool | None = None
    replies: list[Reply] = Field(default_factory=list)
    decision: dict[str, Any] | None = None
    ranking: Ranking | None = None

    def complete(self):
        if self.failed or self.cache_hits or not self.requests:
            return False
        if self.ranking is not None:
            return self.ranking.complete(self.requests)
        return len(self.replies) == len(self.requests) and all(
            reply.text.strip() for reply in self.replies
        )

    def answer(self):
        return compact_json(
            [
                _texts(self),
                self.decision,
                self.ranking.model_dump() if self.ranking else None,
            ]
        )


def _read(path: Path, number: int):
    try:
        with path.open("rb") as stream:
            start = Start.model_validate(strict_json(stream.readline()))
            cases = [Case.model_validate(strict_json(line)) for line in stream]
    except ValidationError as error:
        field = error.errors()[0]["loc"][0]
        # A key in an untrusted recording can itself be a question.
        name = field if field in Start.model_fields | Case.model_fields else ""
        raise ValueError(f"run {number} {name}") from None
    except (OSError, ValueError, RecursionError):
        raise ValueError(f"run {number}") from None
    if not cases or len({case.case_id for case in cases}) != len(cases):
        raise ValueError(f"run {number} case_id")
    if start.request_count != sum(len(case.requests) for case in cases):
        raise ValueError(f"run {number} request_count")
    return start, cases


def _check_starts(starts: Sequence[Start]):
    split = len(starts) // 2
    for number, start in enumerate(starts, 1):
        if start.start_id in {item.start_id for item in starts[: number - 1]}:
            raise ValueError(f"run {number} start_id")
        if start.model_digest != starts[0].model_digest:
            raise ValueError(f"run {number} model_digest")
        if (
            number == split + 1
            and start.image_digest == starts[0].image_digest
        ):
            raise ValueError(f"run {number} image_digest")
        if (
            number not in (1, split + 1)
            and start.image_digest != starts[number - 2].image_digest
        ):
            raise ValueError(f"run {number} image_digest")


def _check_inputs(cases: Sequence[Case], index: int, *, ranked: bool):
    first = cases[0]
    # What a language model gets after its first request depends on its reply.
    end = None if ranked else 1
    asked = [case.requests[:end] for case in cases]
    requests = next(filter(None, asked), None)
    for number, case in enumerate(cases[1:], 2):
        prefix = f"run {number} case {index}"
        if case.case_id != first.case_id:
            raise ValueError(f"{prefix} case_id")
        if case.case_digest != first.case_digest:
            raise ValueError(f"{prefix} case_digest")
        if asked[number - 1] not in ([], requests):
            raise ValueError(f"{prefix} requests")


def _check_ranking(first: Case, case: Case, prefix: str):
    if (
        case.ranking
        and first.ranking
        and case.ranking.scores.keys() != first.ranking.scores.keys()
    ):
        raise ValueError(f"{prefix} dataset_ids")


def _first_difference(a: Sequence[str], b: Sequence[str]):
    return next(
        index
        for index, (left, right) in enumerate(zip_longest(a, b), 1)
        if left != right
    )


def _texts(case: Case):
    return [reply.text for reply in case.replies]


def _text_change(baseline: Case, candidate: Case):
    for index, (a, b) in enumerate(
        zip(_texts(baseline), _texts(candidate), strict=False), 1
    ):
        if a != b:
            return {
                "request": index,
                "first_character": _first_difference(a, b),
            }
    if len(baseline.replies) != len(candidate.replies):
        return {"replies": len(candidate.replies)}
    return {"decision_changed": True}


def _rank_change(baseline: Case, others: Sequence[Case]):
    first = baseline.ranking
    assert first is not None
    candidates = [case.ranking for case in others if case.ranking]
    # Compare the decimal scores on the wire at the inclusive release limit.
    delta = max(
        abs(
            Decimal(str(first.scores[key]))
            - Decimal(str(candidate.scores[key]))
        )
        for candidate in candidates
        for key in first.scores
    )
    changed = any(first.order != case.order for case in candidates)
    first_ten = any(first.order[:10] != case.order[:10] for case in candidates)
    decision = any(
        compact_json(baseline.decision) != compact_json(case.decision)
        for case in others
    )
    shown = any(first.shown != case.shown for case in candidates)
    relevant = any(first.relevant() != case.relevant() for case in candidates)
    above = set(first.relevant(first.order))
    # A dataset counts once, however many starts moved it.
    crossed = (above ^ set(case.relevant(case.order)) for case in candidates)
    return {
        "scores": len(first.scores),
        "first_result_changed": any(
            first.order[0] != case.order[0] for case in candidates
        ),
        "first_ten_replaced": any(
            set(first.order[:10]) != set(case.order[:10])
            for case in candidates
        ),
        "relevance_crossed": len(set[str]().union(*crossed)),
        "order_changed": changed,
        "first_ten_changed": first_ten,
        "decision_changed": decision,
        "shown_order_changed": shown,
        "shown_first_changed": any(
            first.shown[0] != case.shown[0] for case in candidates
        ),
        "shown_ten_replaced": any(
            set(first.shown[:10]) != set(case.shown[:10])
            for case in candidates
        ),
        "relevance_changed": relevant,
        "max_score_delta": float(delta),
        "within_tolerance": not (changed or shown or relevant or decision)
        and delta <= SCORE_LIMIT,
    }


def _matches(baseline: Case, candidate: Case):
    if baseline.decision:
        return compact_json(baseline.decision) == compact_json(
            candidate.decision
        )
    return baseline.answer() == candidate.answer()


def _marks(before: Sequence[Case], after: Sequence[Case]):
    """Count the starts that refused a question, or answered it right.

    A start without a label could be a refusal, so then the count is unknown.
    """
    counts: dict[str, int | str] = {}
    for name in ("refused", "correct"):
        labels = {
            when: [
                label
                for case in cases
                if case.complete()
                and (label := getattr(case, name)) is not None
            ]
            for when, cases in (("before", before), ("after", after))
        }
        total = sum(map(len, labels.values()))
        for when, marks in labels.items() if total else ():
            if total == len(before) + len(after):
                counts[f"{name}_{when}"] = sum(marks)
            else:
                counts[f"{name}_{when}"] = "unknown"
                counts[f"{name}_labels_{when}"] = len(marks)
    return counts


def _compare_replies(before: Sequence[Case], after: Sequence[Case]):
    baseline = before[0]
    row: dict[str, Any] = {"mark": "same"}
    if any(case.answer() != baseline.answer() for case in before[1:]):
        row["mark"] = "old_differs"
    else:
        for number, candidate in enumerate(after, len(before) + 1):
            if candidate.answer() != baseline.answer():
                row.update(mark="new_differs", run=number)
                row.update(_text_change(baseline, candidate))
                break

    # A repeated choice can follow a different preceding prompt. Prefer
    # an exact repeat before counting a change of wording.
    matched = 0
    changed = 0
    for candidate in after:
        matches = [case for case in before if _matches(case, candidate)]
        if not matches:
            continue
        matched += 1
        changed += min(
            sum(
                a != b for a, b in zip_longest(_texts(case), _texts(candidate))
            )
            for case in matches
        )
    return {
        **row,
        "matching_starts": matched,
        "within_tolerance": matched == len(after),
        "wording_changed": changed,
        "unreadable_before": sum(case.unreadable for case in before),
        "unreadable_after": sum(case.unreadable for case in after),
        **_marks(before, after),
    }


def _compare_case(
    cases: Sequence[Case], index: int, *, ranked: bool
) -> dict[str, Any]:
    baseline = cases[0]
    row: dict[str, Any] = {"case_id": baseline.case_id}
    if not all(case.complete() for case in cases):
        if ranked:
            row.update(
                order_changed=False,
                first_ten_changed=False,
                shown_order_changed=False,
                relevance_changed=False,
                decision_changed=False,
                max_score_delta=None,
            )
        else:
            row["matching_starts"] = 0
        return {**row, "mark": "failed"}
    for number, case in enumerate(cases[1:], 2):
        _check_ranking(baseline, case, f"run {number} case {index}")
    if not ranked:
        return {**row, **_compare_replies(cases[:3], cases[3:])}

    row.update(_rank_change(baseline, cases[1:]))
    if baseline.answer() != cases[1].answer():
        return {**row, "mark": "old_differs", "within_tolerance": False}
    for number, candidate in enumerate(cases[2:], 3):
        if candidate.answer() != baseline.answer():
            return {**row, "mark": "new_differs", "run": number}
    return {**row, "mark": "same"}


def _compare(paths: Sequence[Path]):
    if not paths:
        raise ValueError("runs, expected 4 for ranking or 6 for language")
    starts, runs = zip(
        *(_read(path, i) for i, path in enumerate(paths, 1)), strict=True
    )
    ranked = any(case.ranking for run in runs for case in run)
    if ranked and any(case.replies for run in runs for case in run):
        raise ValueError("a language model with a reranker")
    expected = 4 if ranked else 6
    if len(paths) != expected:
        raise ValueError(f"recordings, expected {expected} runs")
    _check_starts(starts)
    for number, run in enumerate(runs, 1):
        if len(run) != len(runs[0]):
            raise ValueError(f"run {number} case_count")
    rows: list[dict[str, Any]] = []
    for index, cases in enumerate(zip(*runs, strict=True), 1):
        _check_inputs(cases, index, ranked=ranked)
        row = _compare_case(cases, index, ranked=ranked)
        dates = [
            case.capture_date or start.capture_date
            for case, start in zip(cases, starts, strict=True)
        ]
        different = len(set(dates) - {None}) > 1
        row["capture_dates"] = dates
        row["different_dates"] = (
            different if different or None not in dates else None
        )
        rows.append(row)
    images = {
        "old_image_digest": starts[0].image_digest,
        "new_image_digest": starts[-1].image_digest,
    }
    old, new = (
        [case for run in half for case in run]
        for half in (runs[: expected // 2], runs[expected // 2 :])
    )
    return images, rows, _marks(old, new)


LANGUAGE_COUNTS = ("wording_changed", "unreadable_before", "unreadable_after")
RANKING_COUNTS = (
    "first_result_changed",
    "first_ten_replaced",
    "shown_order_changed",
    "shown_first_changed",
    "shown_ten_replaced",
    "relevance_crossed",
    "scores",
)


def _counts(rows: Sequence[dict[str, Any]]) -> dict[str, int | float]:
    """Add up what the limits for a named change are about."""

    def total(name: str):
        return sum(row.get(name, 0) for row in rows)

    if any("wording_changed" in row for row in rows):
        return {name: total(name) for name in LANGUAGE_COUNTS}
    if any("order_changed" in row for row in rows):
        return {
            "rankings": len(rows),
            **{name: total(name) for name in RANKING_COUNTS},
            "max_score_delta": max(r["max_score_delta"] or 0 for r in rows),
        }
    return {}


def compare(paths: Sequence[Path]):
    return _compare(paths)[1]


def main(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        images, rows, marks = _compare(args.runs)
    except ValueError as error:
        print(f"Cannot compare {error}.", file=sys.stderr)
        return 2
    print(compact_json(images).decode())
    for row in rows:
        print(compact_json(row).decode())
    counts = _counts(rows)
    if counts:
        print(compact_json({**counts, **marks}).decode())
    if (
        all(r.get("within_tolerance", r["mark"] == "same") for r in rows)
        # The second try can hide this, but the visitor waits longer.
        and counts.get("unreadable_after", 0)
        <= counts.get("unreadable_before", 0)
    ):
        print("Continue the release.")
        return 0
    print(
        "Something changed. Go back, unless the notes of this release "
        "name this change."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
