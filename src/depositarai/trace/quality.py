"""Adapt a sealed trace prefix to the existing offline evaluator."""

import copy
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from depositarai.catalog.bundle import CatalogBundle
from depositarai.quality.contract import validate_cases
from depositarai.serialization import mutable_json

from .contract import COUNT_PAGE_REASON, TraceManifest, validate_event


def _events(exported: Mapping[str, Any]):
    if (
        type(exported) is not dict
        or set(exported) != {"trace_version", "manifest", "complete", "events"}
        or exported["trace_version"] != 1
        or exported["complete"] is not True
        or type(exported["manifest"]) is not dict
        or exported["manifest"].get("sealed") is not True
        or exported["manifest"].get("gaps") != []
        or type(exported["events"]) is not list
        or not 1 <= len(exported["events"]) <= 100
    ):
        raise ValueError("trace_quality_incomplete")
    manifest = TraceManifest.model_validate(exported["manifest"]).model_dump()
    events = [validate_event(value) for value in exported["events"]]
    turns = list(range(1, len(events) + 1))
    if (
        [event["turn"] for event in events] != turns
        or exported["manifest"].get("turns") != turns
        or any(not event["capture"]["complete"] for event in events)
        or any(
            event["shared_search_id"] != manifest.get("shared_search_id")
            for event in events
        )
    ):
        raise ValueError("trace_quality_incomplete")
    return events


def _fresh_prefix(events: Sequence[Mapping[str, Any]]):
    first = events[0]
    if first["identities"]["bff_revision"] is None:
        raise ValueError("trace_quality_source_identity_unavailable")
    empty = {
        "topic": "",
        "time": None,
        "formats": None,
        "extensions": None,
        "unapplied_time": None,
    }
    if first["state_before"] != empty or first["pending_before"] is not None:
        raise ValueError("trace_quality_fresh_prefix_required")
    for event in events:
        if (
            event["epoch"] != first["epoch"]
            or event["consent"] != first["consent"]
            or event["identities"]["bff_revision"]
            != first["identities"]["bff_revision"]
            or event["identities"]["capture_config_sha256"]
            != first["identities"]["capture_config_sha256"]
        ):
            raise ValueError("trace_quality_session_identity_changed")


def _case(plan: Mapping[str, Any], identifier: str):
    validate_cases(plan)
    if len(plan["cases"]) != 1 or plan["cases"][0]["id"] != identifier:
        raise ValueError("trace_quality_one_independent_case_required")
    return plan["cases"][0]


def _reply(event: Mapping[str, Any], number: int, manifest: str):
    output = copy.deepcopy(event["output"])
    if (
        # A degraded turn ran no model, so it is not evidence of one.
        output["status"] in {"unavailable", "degraded"}
        or output["version"] != number
        or event["identities"]["backend_revision"] is None
    ):
        raise ValueError("trace_quality_search_prefix_required")
    search = output["search"]
    if search is not None and (
        search["catalog_manifest_sha256"] != manifest
        or event["identities"]["catalog_manifest_sha256"] != manifest
        or search["parsed_conditions"]
        != event["execution"]["parsed_conditions"]
        or search["applied_conditions"]
        != event["execution"]["applied_conditions"]
    ):
        raise ValueError("trace_quality_identity_mismatch")
    version = output.pop("version")
    if output["reason"] == COUNT_PAGE_REASON:
        output["reason"] = "catalog_count"
    output["revision"] = event["identities"]["backend_revision"]
    return {"version": version, "result": output, **_ranking_evidence(event)}


def _ranking_evidence(event: Mapping[str, Any]):
    stages = event["stages"]
    if stages is None:
        return {}

    def ids(rows: Sequence[Mapping[str, Any]]):
        return [{"dataset_id": row["dataset_id"]} for row in rows]

    evidence: dict[str, Any] = {
        "status": {
            name: stages["status"][name]
            for name in ("bm25", "vector", "rrf", "rerank")
        },
        "rrf": ids(stages["rrf"]),
        "rerank": stages["rerank"],
    }
    for branch in ("bm25", "vector"):
        evidence[branch] = [
            {"form": form["form"], "candidates": ids(form["candidates"])}
            for form in stages[branch]
        ]
    return {"stages": evidence}


def capture(
    exported: Mapping[str, Any],
    plan: Mapping[str, Any],
    identifier: str,
    bundle: CatalogBundle,
):
    """Bind actual evidence to an independent plan and matching sealed bundle.

    Only a continuous prefix from turn one is supported. SQL fixtures,
    unavailable attempts and degraded plain searches cannot be compressed
    into evaluator-compatible turns.
    """
    events, case = _events(exported), _case(plan, identifier)
    _fresh_prefix(events)
    if len(case["turns"]) > len(events):
        raise ValueError("trace_quality_prefix_missing")
    turns = []
    previous = None
    for number, expected in enumerate(case["turns"], 1):
        event = events[number - 1]
        if event["input"]["query"] != expected["query"]:
            raise ValueError("trace_quality_plan_query_mismatch")
        if previous is not None and (
            event["state_before"] != previous["state_after"]
            or event["pending_before"] != previous["pending_after"]
        ):
            raise ValueError("trace_quality_state_discontinuous")
        reply = _reply(event, number, bundle.manifest_sha256)
        search = reply["result"]["search"]
        identifiers = (
            [card["dataset_id"] for card in search["cards"]]
            if search is not None
            else []
        )
        metadata = {
            key: mutable_json(bundle.condition_metadata[key])
            for key in identifiers
            if key in bundle.condition_metadata
        }
        turns.append(
            {
                "query": expected["query"],
                "expected": copy.deepcopy(expected["expected"]),
                "response": reply,
                "source_metadata": metadata,
            }
        )
        previous = event
    value = {
        "schema_version": 1,
        "capture_dates": sorted(
            {
                datetime.fromisoformat(event["timestamp"]).date().isoformat()
                for event in events[: len(turns)]
            }
        ),
        "cases": [{"id": identifier, "turns": turns}],
    }
    return validate_cases(value, captured=True)
