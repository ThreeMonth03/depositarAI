"""Synthetic two-turn trace and independently authored expectations."""

import copy


IDENTIFIER = "1" * 32
OTHER = "2" * 32
DATASET = "00000000-0000-4000-8000-000000000001"
STAMP = "2026-11-12T00:00:00+00:00"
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


def event(turn=1, *, identifier=IDENTIFIER, manifest=MANIFEST):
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
    return {
        "trace_version": 2,
        "test_session_id": identifier,
        "epoch": 0,
        "turn": turn,
        "request_id": f"{turn:032x}",
        "upstream_request_id": f"upstream-{turn}",
        "timestamp": STAMP,
        "consent": {
            "notice_version": "search-trace-v1",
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
            "kind": "legacy_conditions",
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
                    }
                ],
                "ranking": "opensearch-haystack-rrf",
                "rerank_status": "disabled",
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
            },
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
        "unavailable_trace": ["model_identity", "runtime_config_identity"],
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

    from search.catalog.build import builder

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
                "resources": [{"format": "CSV"}],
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


# The plans that turn the version 2 fixture's states into each other.
PLANS = {
    1: {
        "action": "new_search",
        "topic": "climate",
        "topic_zh": None,
        "time_op": "set",
        "time": {"start": "2024-01-01", "end": "2024-12-31"},
        "lunar_time": None,
        "relative_time": None,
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
        "topic_zh": None,
        "time_op": "set",
        "time": {"start": "2023-01-01", "end": "2023-12-31"},
        "lunar_time": None,
        "relative_time": None,
        "formats": "keep",
        "extensions": "keep",
        "reason": "none",
    },
}


def event_v3(turn=1, *, identifier=IDENTIFIER, manifest=MANIFEST, score=None):
    """The same turn as event(), written by a version 3 producer."""
    value = event(turn, identifier=identifier, manifest=manifest)
    value["trace_version"] = 3
    value["execution"] = {
        "kind": "condition_edits",
        "plan": copy.deepcopy(PLANS[turn]),
        "parsed_conditions": value["execution"]["parsed_conditions"],
        "applied_conditions": value["execution"]["applied_conditions"],
    }
    search = value["output"]["search"]
    search["relevant_count"] = None
    for card in search["cards"]:
        card["rerank_score"] = score
    if score is not None:
        search["ranking"] = "nvidia-rerank"
        search["rerank_status"] = "applied"
        search["relevant_count"] = int(score >= -2.0)
    value["unavailable_trace"] = [
        "branch_candidates_and_scores",
        "rrf_candidate_order_and_scores",
        "reranker_complete_order",
        "model_identity",
        "runtime_config_identity",
    ] + ([] if score is not None else ["reranker_scores"])
    return value


def event_v4(turn=1, *, identifier=IDENTIFIER, manifest=MANIFEST, bundle=None):
    from search.reranker.contract import PASSAGE_VERSION, passage, text_sha256

    value = event_v3(turn, identifier=identifier, manifest=manifest, score=4.5)
    value["trace_version"] = 4
    topic = value["state_after"]["topic"]
    value["output"]["search"]["rerank_replay"] = {
        "bundle_id": bundle.bundle_id if bundle else "1" * 64,
        "catalog_manifest_sha256": manifest,
        "model_id": "example/reranker",
        "model_revision": "c" * 40,
        "passage_version": PASSAGE_VERSION,
        "queries": [{"text": topic, "sha256": text_sha256(topic)}],
        "inputs": [
            {
                "dataset_id": DATASET,
                "query_index": 0,
                "passage_sha256": text_sha256(
                    passage(bundle.documents[0])
                    if bundle
                    else "Title: 氣候資料"
                ),
            }
        ],
    }
    return value


def event_v5(turn=1, **options):
    from search.api.shared.stages import capture_stages

    value = event_v4(turn, **options)
    value["trace_version"] = 5
    value["consent"]["notice_version"] = "search-trace-v2"
    with capture_stages(True) as trace:
        value["stages"] = trace.turn_data()
    value["overview"] = {
        "status": "skipped",
        "reason": "not_requested",
        "dataset_ids": [],
        "input_count": 0,
        "candidates": [],
    }
    return value


def event_v6(turn=1, **options):
    from search.reranker.contract import (
        MODEL_ID,
        MODEL_REVISION,
        MODEL_SHA256,
        PROMPT_SHA256,
        replay_release_id,
    )

    value = event_v5(turn, **options)
    value["trace_version"] = 6
    value["consent"]["notice_version"] = "search-trace-v3"
    value["stages"]["status"]["rerank"] = "executed"
    value["stages"]["rerank"] = [{"dataset_id": DATASET, "score": 4.5}]
    replay = value["output"]["search"]["rerank_replay"]
    replay.update(
        model_id=MODEL_ID,
        model_revision=MODEL_REVISION,
        model_sha256=MODEL_SHA256,
        prompt_sha256=PROMPT_SHA256,
        release_id=replay_release_id(replay["bundle_id"], REVISION),
        release_revision=REVISION,
        calls=[[0]],
        cache_hits=[],
    )
    return value


def event_v7(turn=1, **options):
    value = event_v6(turn, **options)
    value["trace_version"] = 7
    return value


def overview_update(value):
    return {
        key: value[key]
        for key in ("test_session_id", "turn", "epoch", "request_id")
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
                    "decision": "unsupported_time",
                }
            ],
        },
    }
