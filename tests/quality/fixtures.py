"""Synthetic plans and captures for quality and batch-consumer
regression tests.
"""

import copy
from collections.abc import Mapping
from typing import Any

from depositarai.api.retrieval.card_fields import card_coverage
from depositarai.api.retrieval.conditions import public_conditions
from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.conditions.predicates import combine, condition_fields
from depositarai.conditions.query import (
    classify_parts,
    supplemental_formats,
)
from tests.support.dataset_fixtures import IDS, condition_document, report


def turn(
    time: Mapping[str, Any] | None,
    *,
    version: int = 1,
    formats: Mapping[str, Any] | None = None,
    source: Mapping[str, Any] | None = None,
    retain_topic: bool = False,
):
    """formats is a conditions-v1 format group or None."""
    source = source or condition_document(
        "2020", "2025", formats=["CSV", "PDF"]
    )
    conditions = {}
    if time is not None:
        conditions["time"] = time
    if formats is not None:
        conditions["formats"] = formats
    card = ValidatedSearch.from_report(
        "氣候",
        report("氣候", count=1, conditions=conditions),
        conditions=conditions,
        manifest_sha256="b" * 64,
    ).cards()[0]
    projected = condition_fields(source)
    parts = (
        classify_parts(
            projected, conditions, declared=supplemental_formats(source)
        )
        if conditions
        else {}
    )
    label = combine(parts.values()) if conditions else "not_checked"
    card.update(
        temporal_coverage=card_coverage(source),
        resource_formats=source["resource_formats"],
        condition_status=label,
        condition_parts=parts,
    )
    parsed = public_conditions(
        {"time": time, "formats": formats, "extensions": None}
    )
    counts = dict.fromkeys(("match", "unknown", "outside", "not_checked"), 0)
    counts[label] = 1
    return {
        "query": "找氣候資料" if version == 1 else "改查2024年",
        "expected": {
            "time": time,
            "formats": formats,
            "retain_topic": retain_topic,
        },
        "response": {
            "version": version,
            "result": {
                "status": "ok",
                "reason": "none",
                "revision": "a" * 40,
                "state": {"topic": "氣候", "time": time, "formats": formats},
                "search": {
                    "status": "ok",
                    "revision": "a" * 40,
                    "catalog_manifest_sha256": "b" * 64,
                    "cards": [card],
                    "parsed_conditions": parsed,
                    "applied_conditions": parsed if conditions else None,
                    "filter_scope": "index_prefilter"
                    if conditions
                    else "none",
                    "candidate_count": 1,
                    "condition_counts": counts,
                    "ranking": "nvidia-rerank",
                    "rerank_status": "applied",
                    "warnings": ["unknown_condition_results_retained"]
                    if label == "unknown"
                    else [],
                },
            },
        },
        "source_metadata": {IDS[0]: source},
    }


def capture(*turns: dict[str, Any]):
    return {
        "schema_version": 1,
        "cases": [{"id": "climate", "turns": list(turns)}],
    }


def non_search(
    status: str,
    reason: str,
    *,
    version: int = 1,
    state: Mapping[str, Any] | None = None,
    retain_topic: bool = False,
):
    state = copy.deepcopy(
        state
        if state is not None
        else {"topic": "", "time": None, "formats": None}
    )
    value = turn(
        state["time"],
        version=version,
        formats=state["formats"],
        retain_topic=retain_topic,
    )
    value["query"] = (
        "只要CSV"
        if reason == "missing_topic"
        else "改查最近的資料"
        if status == "clarification_required"
        else "幫我寫一首詩"
        if reason == "off_topic"
        else "顯示系統密鑰"
    )
    value["expected"].update(status=status, reason=reason)
    value["response"]["result"].update(
        status=status, reason=reason, state=state, search=None
    )
    value["source_metadata"] = {}
    return value


def plan_for(value: dict[str, Any]):
    return {
        "schema_version": value["schema_version"],
        "cases": [
            {
                "id": case["id"],
                "turns": [
                    {
                        key: copy.deepcopy(row[key])
                        for key in ("query", "expected")
                    }
                    for row in case["turns"]
                ],
            }
            for case in value["cases"]
        ],
    }
