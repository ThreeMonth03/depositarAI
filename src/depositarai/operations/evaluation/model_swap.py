"""Compare four private recordings, two starts per image.

PYTHONPATH=src python -m depositarai.operations.evaluation.model_swap \
    old1.jsonl old2.jsonl new1.jsonl new2.jsonl

Use invented cases only. Each file has a Start line followed by Case lines
in execution order. Requests are the exact UTF-8 bodies sent to the model.
Dates are UTC capture days, not dates read from the model.
Cache hits are separate. Keep replies, prompts and decisions private.
"""

import argparse
import math
import sys
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path
from typing import Annotated, Any, cast

from pydantic import AfterValidator, Field, ValidationError

from depositarai.api.retrieval.relevance import relevance_cutoff
from depositarai.api.shared.schemas import StrictModel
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
    # A diagnostic recording can supply the actual visible output tokens.
    tokens: list[str] | None = None


class Ranking(StrictModel):
    scores: dict[Identifier, float]
    order: list[Identifier]
    shown: list[Identifier]

    def complete(self, requests: list[str]):
        try:
            count = 0
            for body in requests:
                passages = strict_json(body.encode())["passages"]
                if not isinstance(passages, list):
                    return False
                count += len(cast(list[object], passages))
        except (ValueError, KeyError, TypeError, RecursionError):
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

    def relevant(self):
        cutoff = relevance_cutoff(max(self.scores.values()))
        return [key for key in self.shown if self.scores[key] >= cutoff]


class Case(StrictModel):
    capture_date: CaptureDate | None = None
    case_id: Identifier
    case_digest: Digest
    requests: list[str]
    cache_hits: int = Field(default=0, ge=0)
    failed: bool = False
    replies: list[Reply] = Field(default_factory=list)
    decision: dict[str, Any] | None = None
    ranking: Ranking | None = None

    def complete(self):
        if self.failed or self.cache_hits or not self.requests:
            return False
        if self.ranking is not None:
            return not self.replies and self.ranking.complete(self.requests)
        return len(self.replies) == len(self.requests) and all(
            reply.text.strip()
            and (reply.tokens is None or "".join(reply.tokens) == reply.text)
            for reply in self.replies
        )

    def answer(self):
        return (
            [reply.text for reply in self.replies],
            self.decision,
            self.ranking,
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
    for number, start in enumerate(starts, 1):
        if start.start_id in {item.start_id for item in starts[: number - 1]}:
            raise ValueError(f"run {number} start_id")
        if start.model_digest != starts[0].model_digest:
            raise ValueError(f"run {number} model_digest")
        if number == 3 and start.image_digest == starts[0].image_digest:
            raise ValueError(f"run {number} image_digest")
        if (
            number in (2, 4)
            and start.image_digest != starts[number - 2].image_digest
        ):
            raise ValueError(f"run {number} image_digest")


def _check_inputs(cases: Sequence[Case], index: int):
    first = cases[0]
    requests = next((case.requests for case in cases if case.requests), None)
    for number, case in enumerate(cases[1:], 2):
        prefix = f"run {number} case {index}"
        if case.case_id != first.case_id:
            raise ValueError(f"{prefix} case_id")
        if case.case_digest != first.case_digest:
            raise ValueError(f"{prefix} case_digest")
        if case.requests and case.requests != requests:
            raise ValueError(f"{prefix} requests")


def _check_ranking(first: Case, case: Case, prefix: str):
    if bool(case.ranking) != bool(first.ranking):
        raise ValueError(f"{prefix} ranking")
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


def _text_change(old: Case, new: Case):
    for index, (a, b) in enumerate(
        zip(old.replies, new.replies, strict=True), 1
    ):
        if a.text != b.text:
            return {
                "request": index,
                "first_token": _first_difference(a.tokens, b.tokens)
                if a.tokens is not None and b.tokens is not None
                else None,
                "first_character": _first_difference(a.text, b.text),
            }
    return {"decision_changed": True}


def _rank_change(old: Ranking, new: list[Ranking]):
    # Compare the decimal scores on the wire at the inclusive release limit.
    delta = max(
        abs(
            Decimal(str(old.scores[key])) - Decimal(str(candidate.scores[key]))
        )
        for candidate in new
        for key in old.scores
    )
    changed = any(old.order != case.order for case in new)
    shown = any(old.shown != case.shown for case in new)
    relevant = any(old.relevant() != case.relevant() for case in new)
    return {
        "order_changed": changed,
        "shown_order_changed": shown,
        "relevance_changed": relevant,
        "max_score_delta": float(delta),
        "within_tolerance": not (changed or shown or relevant)
        and delta <= SCORE_LIMIT,
    }


def _compare_case(cases: Sequence[Case], index: int) -> dict[str, Any]:
    old, repeat, *new = cases
    row: dict[str, Any] = {"case_id": old.case_id}
    if not all(case.complete() for case in cases):
        return {**row, "mark": "failed"}
    for number, case in enumerate(cases[1:], 2):
        _check_ranking(old, case, f"run {number} case {index}")
    if old.answer() != repeat.answer():
        return {**row, "mark": "old_differs"}
    if old.ranking:
        for number, candidate in enumerate(new, 3):
            if candidate.decision != old.decision:
                return {
                    **row,
                    "mark": "new_differs",
                    "run": number,
                    "decision_changed": True,
                }
        rankings = [case.ranking for case in new if case.ranking is not None]
        if all(rank == old.ranking for rank in rankings):
            return {**row, "mark": "same"}
        return {
            **row,
            "mark": "new_differs",
            **_rank_change(old.ranking, rankings),
        }
    for number, candidate in enumerate(new, 3):
        if candidate.answer() == old.answer():
            continue
        row.update(mark="new_differs", run=number)
        return {**row, **_text_change(old, candidate)}
    return {**row, "mark": "same"}


def compare(paths: Sequence[Path]):
    if len(paths) != 4:
        raise ValueError("runs")
    starts, runs = zip(
        *(_read(path, i) for i, path in enumerate(paths, 1)), strict=True
    )
    _check_starts(starts)
    for number, run in enumerate(runs, 1):
        if len(run) != len(runs[0]):
            raise ValueError(f"run {number} case_count")
    rows: list[dict[str, Any]] = []
    for index, cases in enumerate(zip(*runs, strict=True), 1):
        _check_inputs(cases, index)
        row = _compare_case(cases, index)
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
    return rows


def main(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs=4, type=Path)
    args = parser.parse_args(argv)
    try:
        rows = compare(args.runs)
    except ValueError as error:
        print(f"Cannot compare {error}.", file=sys.stderr)
        return 2
    for row in rows:
        print(compact_json(row).decode())
    if all(row.get("within_tolerance", row["mark"] == "same") for row in rows):
        print("Continue the release.")
        return 0
    print("Return to the previous release.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
