"""Summarize the first observed operational failure in each trace turn."""

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.api.shared.stages import PLANNING_STAGES, TURN_STAGES
from depositarai.serialization import strict_json

from . import files
from .contract import TraceManifest, validate_event
from .limits import TraceLimits


def _read(fd: int, name: str, limit: int, remaining: int):
    if remaining < 1:
        raise ValueError("trace_replay_session_limit")
    return private_io.read_file(
        fd, name, mode=0o600, max_bytes=min(limit, remaining)
    )


def read_export(path: str | Path, limits: TraceLimits):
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


def _read_events(
    fd: int, names: Sequence[str], limits: TraceLimits, remaining: int
):
    events, seen = [], set()
    for name in names:
        if type(name) is not str or not files.EVENT_NAME.fullmatch(name):
            raise ValueError("trace_replay_invalid_file_name")
        if name in seen:
            raise ValueError("trace_replay_duplicate_event")
        seen.add(name)
        raw = _read(fd, name, limits.max_event_bytes, remaining)
        remaining -= len(raw)
        event = validate_event(strict_json(raw))
        if name != f"turn-{event['turn']:03d}.json":
            raise ValueError("trace_replay_turn_mismatch")
        events.append(event)
    return events


def _events(trace: Mapping[str, Any], manifest: Mapping[str, Any]):
    events = trace["events"]
    if (
        type(trace["trace_version"]) is not int
        or trace["trace_version"] != 1
        or type(events) is not list
        or len(events) > 100
    ):
        raise ValueError("trace_replay_invalid_export")
    by_turn = {}
    for event in map(validate_event, events):
        if (
            event["shared_search_id"] != manifest["shared_search_id"]
            or event["turn"] in by_turn
        ):
            raise ValueError("trace_replay_event_mismatch")
        by_turn[event["turn"]] = event
    return by_turn


def _first_failure(
    stages: Mapping[str, Any] | None, overview: Mapping[str, Any]
):
    if stages is not None:
        status = stages["status"]
        for name in PLANNING_STAGES:
            if status[name] == "failed":
                return name if name == "Commit" else "planning"
        if stages["first_recall_failure"] is not None:
            return stages["first_recall_failure"]
        for name in TURN_STAGES:
            if status[name] == "failed":
                return name
    if overview["status"] == "failed" and not _missing_overview(overview):
        return (
            "overview" if stages is not None else "unknown (overview failed)"
        )
    return None


def _missing_overview(overview: Mapping[str, Any]):
    return (
        overview["reason"] in {"unavailable", "evidence_unavailable"}
        or overview["status"] == "unmeasured"
    )


def _unmeasured(stages: Mapping[str, Any] | None, overview: Mapping[str, Any]):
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


def _gaps(
    missing: list[str],
    stages: Mapping[str, Any] | None,
    overview: Mapping[str, Any],
    has_gap: bool,
):
    if (
        stages is not None
        and stages["status"]["rerank"] == "executed"
        and any(candidate["score"] is None for candidate in stages["rerank"])
    ):
        missing.append("rerank scores")
    if overview["input_count"] > sum(
        row["decision"] != "metadata_fallback"
        for row in overview["candidates"]
    ):
        missing.append("some overview candidates")
    if has_gap:
        missing.append("capture gap")
    return ", ".join(missing) or "—"


def _row(turn: int, event: Mapping[str, Any] | None, has_gap: bool):
    if event is None:
        return f"| {turn} | unknown | turn event | trace |"
    stages, overview = event["stages"], event["overview"]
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


def render(trace: Mapping[str, Any]):
    """Print only fixed stage labels and turn numbers, including gaps."""
    manifest = TraceManifest.model_validate(trace["manifest"]).model_dump()
    files.session_id(manifest["shared_search_id"])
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
