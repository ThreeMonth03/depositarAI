"""Summarize the first observed operational failure in each trace turn."""

import os

from pydantic import ValidationError

from depositarai.api.shared.stage_contract import (
    LegacyOverviewStage,
    OverviewStage,
    TurnStages,
)
from depositarai.api.shared.stages import PLANNING_STAGES, TURN_STAGES
from depositarai.operations.shared import private_io
from depositarai.serialization import strict_json

from . import files
from .contract import validate_event


def _read(fd, name, limit, remaining):
    if remaining < 1:
        raise ValueError("trace_replay_session_limit")
    return private_io.read_file(
        fd, name, mode=0o600, max_bytes=min(limit, remaining)
    )


def read_export(path, limits):
    """Read the fixed, private directory layout made by trace export."""
    fd = private_io.open_directory(path)
    try:
        raw = _read(
            fd, "manifest.json", files.MANIFEST_BYTES, limits.max_session_bytes
        )
        value = strict_json(raw)
        if type(value) is not dict:
            raise ValueError("trace_replay_invalid_manifest")
        names = value.pop("event_files")
        if type(names) is not list or len(names) > limits.max_turns:
            raise ValueError("trace_replay_invalid_file_list")
        value["events"] = _read_events(
            fd, names, limits, limits.max_session_bytes - len(raw)
        )
        return value
    finally:
        os.close(fd)


def _read_events(fd, names, limits, remaining):
    events, seen = [], set()
    for name in names:
        if type(name) is not str or not files.EVENT_NAME.fullmatch(name):
            raise ValueError("trace_replay_invalid_file_name")
        if name in seen:
            raise ValueError("trace_replay_duplicate_event")
        seen.add(name)
        raw = _read(fd, name, limits.max_event_bytes, remaining)
        remaining -= len(raw)
        event = event_for_replay(strict_json(raw))
        if name != f"turn-{event['turn']:03d}.json":
            raise ValueError("trace_replay_turn_mismatch")
        events.append(event)
    return events


def _incomplete(value, model):
    if value is None:
        return True
    try:
        model.model_validate(value)
    except ValidationError as error:
        return all(
            item["type"] == "missing"
            for item in error.errors(include_input=False)
        )
    return False


def event_for_replay(value):
    """Read older or incomplete diagnostics without relaxing trace writes."""
    if type(value) is not dict or value.get("trace_version") not in (5, 6, 7):
        return validate_event(value)
    value = value.copy()
    stages = value.get("stages")
    status = stages.get("status") if type(stages) is dict else None
    if _incomplete(stages, TurnStages) or (
        type(status) is dict and set(TURN_STAGES) - status.keys()
    ):
        value["stages"] = None
    overview_model = (
        OverviewStage if value["trace_version"] == 7 else LegacyOverviewStage
    )
    if _incomplete(value.get("overview"), overview_model):
        value["overview"] = {
            "status": "unmeasured",
            "reason": "evidence_unavailable",
            "dataset_ids": [],
            "input_count": 0,
            "candidates": [],
        }
    return validate_event(value)


def _events(trace, manifest):
    events = trace["events"]
    if (
        type(trace["trace_version"]) is not int
        or trace["trace_version"] != 1
        or type(events) is not list
        or len(events) > 100
    ):
        raise ValueError("trace_replay_invalid_export")
    by_turn = {}
    for event in map(event_for_replay, events):
        if (
            event["test_session_id"] != manifest["test_session_id"]
            or event["turn"] in by_turn
        ):
            raise ValueError("trace_replay_event_mismatch")
        by_turn[event["turn"]] = event
    return by_turn


def _first_failure(stages, overview):
    if stages is not None:
        status = stages["status"]
        for name in ("planning", *PLANNING_STAGES):
            if status.get(name) == "failed":
                return name if name == "Commit" else "planning"
        if stages["first_recall_failure"] is not None:
            return stages["first_recall_failure"]
        for name in TURN_STAGES:
            if status.get(name) == "failed":
                return name
    if overview is not None and (
        overview["status"] == "failed" and not _missing_overview(overview)
    ):
        return (
            "overview" if stages is not None else "unknown (overview failed)"
        )
    return None


def _missing_overview(overview):
    return (
        overview is None
        or overview["reason"]
        in {
            "unavailable",
            "evidence_unavailable",
        }
        or overview["status"] == "unmeasured"
    )


def _unmeasured(stages, overview):
    missing = (
        ["turn stages"]
        if stages is None
        else [
            name
            for name in TURN_STAGES
            if stages["status"][name] == "unmeasured"
        ]
    )
    if _missing_overview(overview):
        missing.append("overview")
    return missing


def _gaps(missing, stages, overview, has_gap):
    if (
        stages is not None
        and stages["status"]["rerank"] == "executed"
        and any(candidate["score"] is None for candidate in stages["rerank"])
    ):
        missing.append("rerank scores")
    if overview is not None and overview["input_count"] > sum(
        row["decision"] != "metadata_fallback"
        for row in overview["candidates"]
    ):
        missing.append("some overview candidates")
    if has_gap:
        missing.append("capture gap")
    return ", ".join(missing) or "—"


def _row(turn, event, has_gap):
    if event is None:
        return f"| {turn} | unknown | turn event | trace |"
    stages, overview = event.get("stages"), event.get("overview")
    unmeasured = _unmeasured(stages, overview)
    failure = _first_failure(stages, overview)
    if failure is None:
        failure = (
            "unknown"
            if unmeasured or event["output"]["status"] == "unavailable"
            else "none recorded"
        )
    missing = _gaps(unmeasured, stages, overview, has_gap)
    return f"| {turn} | {failure} | {missing} | trace |"


def render(trace):
    """Print only fixed stage labels and turn numbers, including gaps."""
    manifest = trace["manifest"]
    files.session_id(manifest["test_session_id"])
    files._turns(manifest["turns"], 100)
    files._gaps(manifest["gaps"])
    events = _events(trace, manifest)
    gaps = {row["turn"] for row in manifest["gaps"]}
    last = max({0, *manifest["turns"], *events, *gaps})
    lines = [
        "| Turn | First observed failure | Missing observations | Basis |",
        "| ---: | --- | --- | --- |",
    ]
    lines.extend(
        _row(turn, events.get(turn), turn in gaps)
        for turn in range(1, last + 1)
    )
    return "\n".join(lines)
