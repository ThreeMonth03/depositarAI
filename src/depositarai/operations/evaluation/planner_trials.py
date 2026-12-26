"""Score 20 bilingual groups of follow-ups, one turn at a time.

Set SEARCH_API_ANSWER_ADDRESS to the model service. For an OpenAI service
also set SEARCH_API_ANSWER_API and SEARCH_API_ANSWER_MODEL as on the site.

PYTHONPATH=src python -m depositarai.operations.evaluation.planner_trials \
    run.jsonl

Repeat the command to continue. Use a separate file for --format-hints.
Times include retries. The eight-second target is per turn, not a timeout.
"""

import argparse
import fcntl
import hashlib
import json
import math
import statistics
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, BinaryIO, cast

from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.conditions.query import is_area_preference
from depositarai.ollama import AnswerModelClient
from depositarai.serialization import canonical_json, strict_json

from .planner_cases import Expected, Group, Trial, groups
from .turn_roles import replay

CHECKS = ("request", "paraphrase", "change")


def _topic_matches(topic: str, expected: Expected):
    if not expected.concepts:
        return topic.casefold() == expected.state.topic.casefold()
    # These alternatives belong only to the answer key. Match both concepts
    # in either order, with no unrequested subject left over.
    words = "".join(topic.casefold().split())
    for forms in expected.concepts:
        for form in forms:
            if form in words:
                words = words.replace(form, "", 1)
                break
        else:
            return False
    return not words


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


def score(row: dict[str, Any], expected: Expected):
    """Compare the final decision with the whole intended search."""
    state = SearchState.model_validate(row["state"])
    wanted, actual = _filters(expected.state), _filters(state)
    wrong = sum(value != wanted.get(key) for key, value in actual.items())
    missed = sum(value != actual.get(key) for key, value in wanted.items())
    calls = row["calls"]
    checks = {
        "timeout": all(call["status"] != "timeout" for call in calls),
        "action": row["kind"] == expected.kind,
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
        if row["run"] != identity or row["index"] != len(results):
            raise ValueError("expected the same run in turn order")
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


def _run(
    stream: BinaryIO,
    planner: AnswerModelClient,
    trials: list[Trial],
    identity: str,
    hints: bool,
):
    results = _read(stream, identity)
    if len(results) > len(trials):
        raise ValueError("too many completed turns")
    for index in range(len(results), len(trials)):
        trial = trials[index]
        outcome = replay(planner, trial.turn, production=True, hints=hints)
        result = score(outcome, trial.expected)
        row = {"run": identity, "index": index, "score": asdict(result)}
        stream.write(canonical_json(row))
        stream.flush()
        results.append(result)
    return results


def main(
    argv: Sequence[str] | None = None, planner: AnswerModelClient | None = None
):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--format-hints", action="store_true")
    args = parser.parse_args(argv)
    suite = groups()
    trials = [
        t for cases in suite.values() for group in cases for t in group.trials
    ]
    service = "fixture"
    if planner is None:
        transport = ModelTransport("answer", keep_alive=-1)
        if not transport.service.address:
            parser.error("set SEARCH_API_ANSWER_ADDRESS")
        service = repr(transport.service)
        planner = AnswerModelClient(transport)
    key = [
        service,
        args.format_hints,
        [
            [
                t.turn.model_dump(),
                {**asdict(t.expected), "state": t.expected.state.model_dump()},
            ]
            for t in trials
        ],
    ]
    identity = hashlib.sha256(canonical_json(key)).hexdigest()
    with args.output.open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stream.seek(0)
        results = _run(stream, planner, trials, identity, args.format_hints)
    _report(suite, results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
