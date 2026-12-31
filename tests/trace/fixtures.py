"""Synthetic two-turn trace and independently authored expectations."""

import copy

from depositarai.api.retrieval.results import card_fields
from depositarai.api.shared.rerank_replay import (
    PASSAGE_VERSION,
    passage,
    replay_release_id,
)
from depositarai.api.shared.stages import capture_stages
from depositarai.reranker.contract import (
    MODEL_ID,
    MODEL_REVISION,
    MODEL_SHA256,
    PROMPT_SHA256,
    text_sha256,
)

IDENTIFIER = "1" * 32
OTHER = "2" * 32
DATASET = "00000000-0000-4000-8000-000000000001"
STAMP = "2026-11-12T00:00:00+00:00"
NOTICE_VERSION = "search-trace-v4"
REVISION = "a" * 40
MANIFEST = "b" * 64
CSV = {"mode": "any", "include": ["CSV"], "exclude": []}


def state(year=None):
    return {
        "topic": "climate" if year else "",
        "time": {"start": f"{year}-01-01", "end": f"{year}-12-31"}
        if year
        else None,
        "formats": CSV if year else None,
        "extensions": None,
        "unapplied_time": None,
    }


# The plans that turn the states of the fixture into each other.
PLANS = {
    1: {
        "action": "new_search",
        "topic": "climate",
        "time_op": "set",
        "time": {"start": "2024-01-01", "end": "2024-12-31"},
        "lunar_time": None,
        "formats": {
            "include": {"mode": "any", "values": ["CSV"]},
            "exclude": "keep",
        },
        "extensions": "keep",
        "reason": "none",
    },
    2: {
        "action": "refine",
        "topic": None,
        "time_op": "set",
        "time": {"start": "2023-01-01", "end": "2023-12-31"},
        "lunar_time": None,
        "formats": "keep",
        "extensions": "keep",
        "reason": "none",
    },
}


def replay(topic, manifest, bundle):
    bundle_id = bundle.bundle_id if bundle else "1" * 64
    text = "Title: 氣候資料"
    if bundle:
        row = bundle.documents[0]
        key = row["dataset_id"]
        fields = card_fields(
            row,
            bundle.condition_metadata[key],
            bundle.display.get(key),
            wanted_formats=None,
            interval=None,
            topic=topic,
        )
        text = passage({**row, **fields})
    return {
        "bundle_id": bundle_id,
        "catalog_manifest_sha256": manifest,
        "model_id": MODEL_ID,
        "model_revision": MODEL_REVISION,
        "model_sha256": MODEL_SHA256,
        "prompt_sha256": PROMPT_SHA256,
        "passage_version": PASSAGE_VERSION,
        "release_id": replay_release_id(bundle_id, REVISION),
        "release_revision": REVISION,
        "queries": [{"text": topic, "sha256": text_sha256(topic)}],
        "inputs": [
            {
                "dataset_id": DATASET,
                "query_index": 0,
                "passage_sha256": text_sha256(text),
            }
        ],
        "calls": [[0]],
        "cache_hits": [],
    }


def event(
    turn=1,
    *,
    identifier=IDENTIFIER,
    manifest=MANIFEST,
    score=4.5,
    bundle=None,
):
    """One recorded turn; without a score, the reranker did not run."""
    year = 2024 if turn == 1 else 2023
    after = state(year)
    conditions = {
        "time": dict(
            after["time"],
            field="data_coverage",
            relation="overlaps",
            endpoints="inclusive",
        ),
        "place": None,
        "formats": copy.deepcopy(CSV),
        "extensions": None,
    }
    with capture_stages(True) as trace:
        stages = trace.turn_data()
    if score is not None:
        stages["status"]["rerank"] = "executed"
        stages["rerank"] = [{"dataset_id": DATASET, "score": score}]
    return {
        "trace_version": 7,
        "shared_search_id": identifier,
        "epoch": 0,
        "turn": turn,
        "request_id": f"{turn:032x}",
        "upstream_request_id": f"upstream-{turn}",
        "timestamp": STAMP,
        "consent": {
            "consent_version": NOTICE_VERSION,
            "consented_at": STAMP,
        },
        "context": {"reference_time": STAMP, "timezone": "Asia/Taipei"},
        "input": {
            "query": "climate 2024 CSV" if turn == 1 else "use 2023",
            "top_k": 5,
        },
        "state_before": state() if turn == 1 else state(2024),
        "pending_before": None,
        "execution": {
            "kind": "condition_edits",
            "plan": copy.deepcopy(PLANS[min(turn, 2)]),
            "parsed_conditions": copy.deepcopy(conditions),
            "applied_conditions": copy.deepcopy(conditions),
        },
        "state_after": after,
        "pending_after": None,
        "output": {
            "version": turn,
            "status": "ok",
            "reason": "none",
            "message": "one dataset",
            "state": copy.deepcopy(after),
            "notices": [],
            "search": {
                "request_id": f"upstream-{turn}",
                "revision": REVISION,
                "catalog_manifest_sha256": manifest,
                "status": "ok",
                "cards": [
                    {
                        "rank": 1,
                        "dataset_id": DATASET,
                        "title": "Climate observations",
                        "resource_formats": ["CSV"],
                        "temporal_coverage": {
                            "start": "2020",
                            "end": "2025",
                            "status": "complete",
                            "source": "metadata",
                        },
                        "condition_status": "match",
                        "condition_parts": {
                            "time": "match",
                            "formats": "match",
                        },
                        "rerank_score": score,
                    }
                ],
                "ranking": "opensearch-haystack-rrf"
                if score is None
                else "nvidia-rerank",
                "rerank_status": "disabled" if score is None else "applied",
                "candidate_count": 1,
                "condition_counts": {
                    "match": 1,
                    "unknown": 0,
                    "outside": 0,
                    "not_checked": 0,
                },
                "warnings": [],
                "filter_scope": "index_prefilter",
                "parsed_conditions": copy.deepcopy(conditions),
                "applied_conditions": copy.deepcopy(conditions),
                "relevant_count": None
                if score is None
                else int(score >= -2.0),
                "rerank_replay": None
                if score is None
                else replay(after["topic"], manifest, bundle),
            },
        },
        "stages": stages,
        "overview": {
            "status": "skipped",
            "reason": "not_requested",
            "dataset_ids": [],
            "input_count": 0,
            "candidates": [],
        },
        "identities": {
            "bff_revision": "c" * 40,
            "backend_revision": REVISION,
            "catalog_manifest_sha256": manifest,
            "capture_config_sha256": "d" * 64,
            "model_identity": None,
        },
        "timing_ms": {"bff_total": 2.0, "backend_total": 1.0},
        "capture": {"complete": True, "gaps": []},
        "unavailable_trace": [
            "branch_candidates_and_scores",
            "rrf_candidate_order_and_scores",
            "model_identity",
            "runtime_config_identity",
            *(
                ["reranker_complete_order", "reranker_scores"]
                if score is None
                else []
            ),
        ],
    }


def plan():
    return {
        "schema_version": 1,
        "cases": [
            {
                "id": "climate",
                "turns": [
                    {
                        "query": "climate 2024 CSV",
                        "expected": {
                            "time": {
                                "start": "2024-01-01",
                                "end": "2024-12-31",
                            },
                            "formats": copy.deepcopy(CSV),
                            "retain_topic": False,
                        },
                    },
                    {
                        "query": "use 2023",
                        "expected": {
                            "time": {
                                "start": "2023-01-01",
                                "end": "2023-12-31",
                            },
                            "formats": copy.deepcopy(CSV),
                            "retain_topic": True,
                        },
                    },
                ],
            }
        ],
    }


def sealed_bundle(test, base):
    import json
    from pathlib import Path

    from depositarai.catalog.build import builder

    source = base / "source.jsonl"
    source.write_text(
        json.dumps(
            {
                "id": DATASET,
                "name": "climate-observations",
                "private": False,
                "state": "active",
                "type": "dataset",
                "title": "Climate observations",
                "start_time": "2020",
                "end_time": "2025",
                "created_time": "2026",
                "metadata_created": "2026-01-01T00:00:00",
                "metadata_modified": "2026-01-02T00:00:00",
                "resources": [{"format": "CSV", "name": "daily depth"}],
            }
        )
        + "\n"
    )
    source.chmod(0o600)
    output = base / "bundles"
    output.mkdir(mode=0o700)
    built = builder.build_bundle(source, output)
    bundle = Path(built["bundle_path"])
    for artifact in bundle.iterdir():
        test.addCleanup(artifact.chmod, 0o600)
    test.addCleanup(bundle.chmod, 0o700)
    return bundle, built["manifest_sha256"]


def overview_update(value):
    return {
        key: value[key]
        for key in ("shared_search_id", "turn", "epoch", "request_id")
    } | {
        "overview_update": {
            "status": "failed",
            "reason": "all_removed",
            "dataset_ids": [DATASET],
            "input_count": 1,
            "dataset_cited": [False],
            "candidates": [
                {
                    "sources": [1],
                    "decision": "no_match",
                }
            ],
        },
    }
