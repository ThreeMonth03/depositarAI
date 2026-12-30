"""Record the exact reranker inputs and publish only complete evidence."""

import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from depositarai.api.shared.config import Settings
from depositarai.api.shared.rerank_replay import (
    PASSAGE_VERSION,
    replay_release_id,
)
from depositarai.environment import is_commit
from depositarai.reranker.contract import (
    MODEL_ID,
    MODEL_REVISION,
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
