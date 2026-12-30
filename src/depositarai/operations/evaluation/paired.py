"""Compare one change at a time on the pinned Ollama model.

Set SEARCH_API_ANSWER_ADDRESS for the planner or the summary writer.
The summary uses SEARCH_API_SUMMARY_ADDRESS when present.

PYTHONPATH=src python -m depositarai.operations.evaluation.paired planner
PYTHONPATH=src python -m depositarai.operations.evaluation.paired overview

Each JSON line compares one case. Gains are errors removed by the variant,
losses are errors it introduced. If one side has no usable answer, the pair
has no gains. Times in milliseconds include retries.
"""

import argparse
import json
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from typing import Any, cast

from depositarai.api.conversation.overview import ask
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.api.shared.json_schema import matches_schema
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.stages import capture_stages
from depositarai.ollama import AnswerModelClient

from .planner_cases import groups
from .planner_trials import score
from .turn_roles import capture_date, replay

# Without an answer, no other error of that side is known.
NO_ANSWER = {"failed", "timeout", "incomplete", "invalid_output"}


def _compare(
    case: str,
    language: str,
    baseline: dict[str, Any],
    variant: dict[str, Any],
    name: str,
):
    baseline_errors: set[str] = set(baseline["failures"])
    variant_errors: set[str] = set(variant["failures"])
    answered = NO_ANSWER.isdisjoint(baseline_errors | variant_errors)
    return {
        "case": case,
        "language": language,
        "different_dates": baseline["capture_date"] != variant["capture_date"],
        "baseline": baseline,
        name: variant,
        "gains": sorted(baseline_errors - variant_errors) if answered else [],
        "losses": sorted(variant_errors - baseline_errors),
    }


def _planner(client: AnswerModelClient) -> Iterator[dict[str, Any]]:
    for language, cases in groups().items():
        for group in cases:
            for index, trial in enumerate(group.trials, 1):
                sides: list[dict[str, Any]] = []
                for think in ("low", "medium"):
                    day = capture_date()
                    outcome = replay(
                        client, trial.turn, production=True, think=think
                    )
                    result = score(outcome, trial.expected)
                    sides.append(
                        {
                            **asdict(result),
                            "capture_date": day,
                            "total_ms": sum(result.times),
                        }
                    )
                yield _compare(
                    f"{group.name}-{index}",
                    language,
                    sides[0],
                    sides[1],
                    "medium",
                )


@dataclass(frozen=True)
class _Case:
    name: str
    language: str
    query: str
    records: tuple[tuple[str, str], ...]
    yes: set[int]

    def datasets(self) -> list[dict[str, Any]]:
        return [
            {
                "number": number,
                "title": title,
                "description": notes,
                "organization": "",
                "tags": [],
                "resources": [],
                "coverage": {"start": None, "end": None},
                "file_years": [],
                "formats": ["CSV"],
            }
            for number, (title, notes) in enumerate(self.records, 1)
        ]


CASES = (
    _Case(
        "place",
        "zh-TW",
        "綠島海水溫度",
        (
            ("綠島近岸調查", "每天記錄海水溫度和鹽度。"),
            ("蘭嶼近岸調查", "每月記錄海水溫度和鹽度。"),
        ),
        {1},
    ),
    _Case(
        "species",
        "en",
        "otter sightings",
        (
            ("Otter survey", "Locations and counts from camera traps."),
            ("Mink survey", "Locations and counts from camera traps."),
        ),
        {1},
    ),
    _Case(
        "measurement",
        "zh-TW",
        "茶園土壤酸鹼值",
        (
            ("茶園土壤調查", "採樣測量土壤酸鹼值。"),
            ("茶園管理", "記錄澆水和施肥的次數。"),
        ),
        {1},
    ),
    _Case(
        "no_match",
        "en",
        "stream temperature",
        (
            ("Stream survey", "Water depth at sampling stations."),
            ("Sea survey", "Sea temperature at sampling stations."),
        ),
        set(),
    ),
)


def _judge(
    case: _Case, datasets: list[dict[str, Any]], drafts: list[dict[str, Any]]
):
    # The page keeps the first draft of a source.
    verdicts = {entry["source"]: entry["match"] for entry in reversed(drafts)}
    yes = {source for source, match in verdicts.items() if match == "yes"}
    with capture_stages(True) as trace:
        ask.checked_sentences(
            drafts, datasets, case.query, english=case.language == "en"
        )
    failures = [
        *(f"wrong_yes:{source}" for source in sorted(yes - case.yes)),
        *(f"missing_yes:{source}" for source in sorted(case.yes - yes)),
    ]
    assert trace is not None
    checks = cast(list[dict[str, Any]], trace.overview)
    failures.extend(
        f"discarded:{row['sources'][0]}"
        for row in checks
        if row["decision"]
        in {
            "invalid_sources",
            "metadata_fallback",
            "invalid_text",
            "wrong_language",
        }
    )
    return {
        "failures": failures,
        "verdicts": verdicts,
        "checks": checks,
    }


def _write(
    client: AnswerModelClient,
    case: _Case,
    datasets: list[dict[str, Any]],
    prompt: str,
    query: str,
    schema: dict[str, Any],
) -> dict[str, Any]:
    day = capture_date()
    try:
        result = cast(
            dict[str, Any], client.generate(prompt, query, schema, think="low")
        )
    except (BackendFailure, OSError, ValueError):
        return {"capture_date": day, "unfinished": 1, "failures": ["failed"]}
    side = {
        "capture_date": day,
        "total_ms": result["model_http_ms"],
        "unfinished": int(result["status"] != "ok"),
    }
    if side["unfinished"]:
        return {**side, "failures": ["incomplete"]}
    try:
        drafts = cast(list[dict[str, Any]], ask.draft(result))
        if not matches_schema({"datasets": drafts}, schema):
            raise ValueError
    except (ValueError, RecursionError):
        return {**side, "failures": ["invalid_output"]}
    return {**side, **_judge(case, datasets, drafts)}


def _overview(client: AnswerModelClient) -> Iterator[dict[str, Any]]:
    for case in CASES:
        records = case.datasets()
        prompt = ask.prompt(english=case.language == "en")
        query = ask.model_input(case.query, records)
        schema = cast(dict[str, Any], ask.schema(len(records)))
        baseline = _write(client, case, records, prompt, query, schema)
        fields = schema["properties"]["datasets"]["items"]["properties"]
        fields["contains"] = fields.pop("contains")
        variant = _write(client, case, records, prompt, query, schema)
        yield _compare(
            case.name, case.language, baseline, variant, "match_first"
        )


def main(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", choices=("planner", "overview"))
    args = parser.parse_args(argv)
    role = "answer" if args.trial == "planner" else "summary"
    service = ModelService.from_environment(role)
    if role == "summary" and not service.address:
        role = "answer"
        service = ModelService.from_environment(role)
    if not service.address or service.model:
        parser.error("expected a pinned model")
    client = AnswerModelClient(
        ModelTransport(role, keep_alive=-1, service=service)
    )
    trial = _planner if args.trial == "planner" else _overview
    for row in trial(client):
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
