"""Record the exact reranker inputs, and rebuild them from the catalog."""

import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from depositarai.api.shared.config import Settings
from depositarai.api.shared.rerank_replay import (
    PASSAGE_VERSION,
    passage,
    replay_release_id,
    validate_replay_candidates,
)
from depositarai.catalog.formats import format_labels
from depositarai.environment import is_commit
from depositarai.reranker.contract import (
    MODEL_DIGESTS,
    MODEL_ID,
    MODEL_REVISION,
    PROMPT_SHA256,
    text_sha256,
)


def start_capture() -> dict[str, Any]:
    return {
        "queries": [],
        "inputs": [],
        "calls": [],
        "cache_hits": [],
        "versions": set(),
    }


def publish_replay(result: dict[str, Any], settings: Settings):
    replay = result.pop("_rerank_capture")
    # CatalogBundle.load verified this directory name against the manifest
    # before its documents supplied any retrieval rows.
    if (
        replay is None
        or result["status"] != "ok"
        or result["rerank_status"] != "applied"
        or not result["cards"]
    ):
        return
    match = re.fullmatch(r"sha256-([0-9a-f]{64})", settings.bundle_path.name)
    if match is None or not is_commit(settings.revision):
        return
    versions = replay.pop("versions")
    if len(versions) != 1 or None in versions:
        return
    ((model_sha256, prompt_sha256),) = versions
    bundle_id = match[1]
    result["rerank_replay"] = {
        **replay,
        "bundle_id": bundle_id,
        "catalog_manifest_sha256": result["catalog_manifest_sha256"],
        "model_id": MODEL_ID,
        "model_revision": MODEL_REVISION,
        "model_sha256": model_sha256,
        "prompt_sha256": prompt_sha256,
        "release_id": replay_release_id(bundle_id, settings.revision),
        "release_revision": settings.revision,
        "passage_version": PASSAGE_VERSION,
    }


def record_group(
    replay: dict[str, Any],
    rows: Sequence[Mapping[str, Any]],
    group: Sequence[int],
    payload: Mapping[str, Any],
    sent: Sequence[int],
    versions: Collection[tuple[str, ...] | None],
):
    text = payload["query"]
    query = {"text": text, "sha256": text_sha256(text)}
    queries = replay["queries"]
    if query not in queries:
        queries.append(query)
    index = queries.index(query)
    inputs = replay["inputs"]
    if sent:
        replay["calls"].append([len(inputs) + i for i in sent])
    replay["cache_hits"].extend(
        len(inputs) + i for i in range(len(group)) if i not in sent
    )
    inputs.extend(
        {
            "dataset_id": rows[i]["dataset_id"],
            "query_index": index,
            "passage_sha256": text_sha256(document),
        }
        for i, document in zip(group, payload["passages"], strict=True)
    )
    replay["versions"].update(versions)


def rebuild_replay(
    value: Mapping[str, Any],
    dataset_ids: Sequence[str | None],
    bundle: Any,
    revision: str | None,
    *,
    stages: Any,
):
    """Rebuild verified score inputs and exact reranker request batches."""
    if (
        bundle is None
        or bundle.bundle_id != value["bundle_id"]
        or bundle.manifest_sha256 != value["catalog_manifest_sha256"]
    ):
        raise ValueError("catalog_identity")
    input_ids = validate_replay_candidates(
        value, dataset_ids, revision, bundle.manifest_sha256, stages=stages
    )
    if value["passage_version"] != PASSAGE_VERSION:
        raise ValueError("passage_version")
    if (value["model_id"], value["model_revision"]) != (
        MODEL_ID,
        MODEL_REVISION,
    ) or value["model_sha256"] not in MODEL_DIGESTS.values():
        raise ValueError("model_identity")
    if value["prompt_sha256"] != PROMPT_SHA256:
        raise ValueError("prompt_identity")
    documents = {
        row["dataset_id"]: row
        for row in bundle.documents
        if row["dataset_id"] in input_ids
    }
    rebuilt = []
    for entry in value["inputs"]:
        row = documents.get(entry["dataset_id"])
        if row is None:
            raise ValueError("catalog_dataset")
        # The reranker read the formats that the card showed.
        labels = format_labels(
            row, bundle.condition_metadata[entry["dataset_id"]]
        )
        document = passage({**row, "resource_formats": labels})
        if text_sha256(document) != entry["passage_sha256"]:
            raise ValueError("passage_sha256")
        query = value["queries"][entry["query_index"]]["text"]
        rebuilt.append((query, document))
    calls = [
        {
            "query": rebuilt[batch[0]][0],
            "passages": [rebuilt[index][1] for index in batch],
        }
        for batch in value["calls"]
    ]
    return rebuilt, calls
