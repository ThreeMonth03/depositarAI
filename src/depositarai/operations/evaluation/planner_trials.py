"""Score planner decisions in both languages, one turn at a time.

Set SEARCH_API_ANSWER_ADDRESS to the model service. For an OpenAI service
also set SEARCH_API_ANSWER_API and SEARCH_API_ANSWER_MODEL as on the site.

PYTHONPATH=src python -m depositarai.operations.evaluation.planner_trials \
    run.jsonl

Repeat the command to continue. Use a separate file for --format-hints.
Times include retries. The eight-second target is per turn, not a timeout.

For model_swap, give --image-digest and --start-id and use a new file for
each start. These private recordings include the prompts and replies.
"""

import argparse
import fcntl
import json
import math
import statistics
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, BinaryIO, cast

from depositarai.api.conversation.planning import PlannerRetry
from depositarai.api.conversation.turn import ask
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.conditions.query import is_area_preference
from depositarai.model_policy import ANSWER_MODEL_DIGEST
from depositarai.ollama import AnswerModelClient
from depositarai.operations.shared.digests import canonical_json_sha256
from depositarai.quality.topic import matches_concepts
from depositarai.serialization import canonical_json, strict_json
from depositarai.transport.http import HTTPRequest, HTTPResponse

from .model_swap import Case, Reply, Start
from .planner_cases import Expected, Group, Trial, groups
from .turn_roles import capture_date, replay

CHECKS = ("request", "paraphrase", "change")


def _topic_matches(topic: str, expected: Expected):
    if not expected.concepts:
        return topic.casefold() == expected.state.topic.casefold()
    return matches_concepts(topic, expected.concepts)


def _filters(state: SearchState):
    fields = state.model_dump(exclude_none=True, exclude={"topic", "place"})
    for value in fields.values():
        if isinstance(value, dict) and "include" in value:
            group = cast(dict[str, list[str]], value)
            group["include"].sort()
            group["exclude"].sort()
    if state.place and not is_area_preference(state.place):
        fields["place"] = state.place
    return fields


@dataclass(frozen=True)
class Score:
    failures: list[str]
    times: list[float]
    wrong: int
    missed: int
    doubt: bool
    unfinished: int = 0
    unreadable: int = 0


def _first_unreadable(calls: Sequence[dict[str, Any]]):
    # The second call says why there is one.
    return any(c.get("retry_reason") == PlannerRetry.UNREADABLE for c in calls)


def score(row: dict[str, Any], expected: Expected):
    """Compare the final decision with the whole intended search."""
    state = SearchState.model_validate(row["state"])
    wanted, actual = _filters(expected.state), _filters(state)
    wrong = sum(value != wanted.get(key) for key, value in actual.items())
    missed = sum(value != actual.get(key) for key, value in wanted.items())
    scope = row.get("count_scope")
    calls = row["calls"]
    checks = {
        "timeout": all(call["status"] != "timeout" for call in calls),
        "failed": row["kind"] != "unavailable"
        and all(call["status"] != "failed" for call in calls),
        "action": row["kind"] == expected.kind,
        "count_scope": (
            SearchState.model_validate(scope) if scope is not None else None
        )
        == expected.count_scope,
        "topic": _topic_matches(state.topic, expected),
        "filters": not (wrong or missed),
        "ranking": state.place == expected.state.place
        and not row["latest_first"],
        "record": row["record"] == expected.rank,
        "notices": tuple(row["notices"]) == expected.notices,
    }
    return Score(
        [name for name, passed in checks.items() if not passed],
        [call["model_ms"] for call in calls],
        wrong,
        missed,
        expected.kind == "record_question"
        and expected.rank is None
        and checks["record"]
        and checks["action"]
        and checks["notices"],
        sum(call["status"] == "incomplete" for call in calls),
        int(_first_unreadable(calls)),
    )


def _read(stream: BinaryIO, identity: str):
    """Keep completed turns, discarding only a torn final write."""
    results: list[Score] = []
    for line in stream:
        if not line.endswith(b"\n"):
            stream.seek(-len(line), 1)
            stream.truncate()
            break
        row = strict_json(line)
        if row.get("run") != identity:
            sys.exit("The file has scores of other requests. Use a new file.")
        if row["index"] != len(results):
            raise ValueError("expected the scores in turn order")
        results.append(Score(**row["score"]))
    return results


def _summary(scores: list[Score]):
    times = sorted(t for result in scores for t in result.times)
    passing = [result for result in scores if not result.failures]
    return {
        "correct": len(passing),
        "correct_within_8s": sum(sum(r.times) <= 8000 for r in passing),
        "wrong_restrictions": sum(r.wrong for r in scores),
        "missed_restrictions": sum(r.missed for r in scores),
        "justified_doubts": sum(r.doubt for r in scores),
        "calls": len(times),
        "unfinished": sum(r.unfinished for r in scores),
        "unreadable": sum(r.unreadable for r in scores),
        "total_ms": sum(times),
        "median_ms": statistics.median(times),
        "p95_ms": times[math.ceil(len(times) * 0.95) - 1],
    }


def _report(suite: dict[str, tuple[Group, ...]], results: list[Score]):
    offset = passed = 0
    for language, cases in suite.items():
        start = offset
        for group in cases:
            scores = results[offset : offset + 3]
            passed += all(not s.failures for s in scores)
            print(
                json.dumps(
                    {
                        "language": language,
                        "group": group.name,
                        **{
                            name: asdict(s)
                            for name, s in zip(CHECKS, scores, strict=True)
                        },
                    }
                ),
                flush=True,
            )
            offset += 3
        print(
            json.dumps(
                {"language": language, **_summary(results[start:offset])}
            )
        )
    print(
        json.dumps(
            {
                "groups_passed": passed,
                "groups": offset // 3,
                **_summary(results),
            }
        )
    )


def _trial_input(trial: Trial):
    return [
        trial.turn.model_dump(),
        {
            **asdict(trial.expected),
            "state": trial.expected.state.model_dump(),
            "count_scope": (
                trial.expected.count_scope.model_dump()
                if trial.expected.count_scope is not None
                else None
            ),
        },
    ]


class _AskedError(Exception):
    """Stop a trial at its first request, which it carries."""


class _NoModel:
    pinned = False

    def send(self, request: HTTPRequest, **_limits: float) -> HTTPResponse:
        raise _AskedError(request.body)


def _identity(service: str, trials: list[Trial], hints: bool):
    """Digest what a run asks and expects, so that no other scores mix."""
    model = AnswerModelClient(_NoModel())
    requests: list[str] = []
    for trial in trials:
        try:
            replay(model, trial.turn, production=True, hints=hints)
        except _AskedError as asked:
            requests.append(asked.args[0].decode())
    # A retry can add both a note and an instruction about open limits.
    notes = (ask.SECOND_TRY, ask.ENDS_LIMIT)
    expected = [_trial_input(trial) for trial in trials]
    return canonical_json_sha256(
        [service, ANSWER_MODEL_DIGEST, requests, notes, expected]
    )


class Recording:
    """Keep the actual sends separate from the planner's attempted calls."""

    def __init__(self, start: Start):
        self.start = start
        self.requests: list[str] = []
        self.cases: list[Case] = []

    def sent(self, body: bytes):
        self.requests.append(body.decode())
        self.start.request_count += 1

    def record(
        self,
        index: int,
        trial: Trial,
        outcome: dict[str, Any],
        day: str,
        result: Score,
    ):
        calls: list[dict[str, Any]] = outcome["calls"]
        replies = [Reply(text=c["raw"]) for c in calls if "raw" in c]
        self.cases.append(
            Case(
                case_id=f"turn-{index + 1}",
                capture_date=day,
                case_digest=canonical_json_sha256(_trial_input(trial)),
                requests=self.requests,
                unreadable=_first_unreadable(calls),
                refused=outcome["kind"] == "unsafe",
                correct=not result.failures,
                replies=replies,
                decision={
                    key: value
                    for key, value in outcome.items()
                    if key not in {"id", "query", "calls"}
                },
                failed=any(c["status"] != "ok" for c in calls)
                or outcome["kind"] == "unavailable",
            )
        )
        self.requests = []

    def write(self, stream: BinaryIO):
        for row in (self.start, *self.cases):
            stream.write(canonical_json(row.model_dump()))


def _run(
    stream: BinaryIO,
    planner: AnswerModelClient,
    trials: list[Trial],
    identity: str,
    hints: bool,
    recording: Recording | None,
):
    results = [] if recording else _read(stream, identity)
    if len(results) > len(trials):
        raise ValueError("too many completed turns")
    for index in range(len(results), len(trials)):
        trial = trials[index]
        day = capture_date()
        outcome = replay(planner, trial.turn, production=True, hints=hints)
        result = score(outcome, trial.expected)
        if recording:
            recording.record(index, trial, outcome, day, result)
        else:
            row = {
                "run": identity,
                "index": index,
                "capture_date": day,
                "score": asdict(result),
            }
            stream.write(canonical_json(row))
            stream.flush()
        results.append(result)
    if recording:
        recording.write(stream)
    return results


def _recording(args: argparse.Namespace, parser: argparse.ArgumentParser):
    if args.image_digest is None and args.start_id is None:
        return None
    if args.image_digest is None or args.start_id is None:
        parser.error("expected --image-digest and --start-id")
    try:
        start = Start(
            image_digest=args.image_digest,
            model_digest=ANSWER_MODEL_DIGEST,
            start_id=args.start_id,
            request_count=0,
            capture_date=capture_date(),
        )
    except ValueError:
        parser.error("expected --image-digest and --start-id")
    return Recording(start)


def main(
    argv: Sequence[str] | None = None, planner: AnswerModelClient | None = None
):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--format-hints", action="store_true")
    parser.add_argument("--image-digest")
    parser.add_argument("--start-id")
    args = parser.parse_args(argv)
    recording = _recording(args, parser)
    suite = groups()
    trials = [
        t for cases in suite.values() for group in cases for t in group.trials
    ]
    service = "fixture"
    if planner is None:
        transport = ModelTransport(
            "answer",
            keep_alive=-1,
            on_send=recording.sent if recording else None,
        )
        if not transport.service.address:
            parser.error("set SEARCH_API_ANSWER_ADDRESS")
        if recording and not transport.pinned:
            parser.error("expected a pinned model")
        service = repr(transport.service)
        planner = AnswerModelClient(transport)
    elif recording:
        parser.error("expected a pinned model")
    identity = _identity(service, trials, args.format_hints)
    with args.output.open("xb" if recording else "a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stream.seek(0)
        results = _run(
            stream, planner, trials, identity, args.format_hints, recording
        )
    _report(suite, results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
