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
from depositarai.catalog.query import normalize_query
from depositarai.environment import is_commit
from depositarai.reranker.contract import (
    MODEL_DIGESTS,
    MODEL_ID,
    MODEL_REVISION,
    PROMPT_SHA256,
    text_sha256,
)

from .results import card_fields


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
    topic: str | None,
):
    """Rebuild verified score inputs and exact reranker request batches.

    :param topic: The text of the search, or only its topic. It can have
        chosen the names of files on the cards.
    """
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
    queries = [query["text"] for query in value["queries"]]
    # Which words chose the names of files on a card isn't in the record.
    hints = [normalize_query(text) for text in (topic, *queries) if text]
    rebuilt = []
    for entry in value["inputs"]:
        key = entry["dataset_id"]
        row = documents.get(key)
        if row is None:
            raise ValueError("catalog_dataset")
        # The reranker read what the card showed.
        for hint in (*hints, ""):
            fields = card_fields(
                row,
                bundle.condition_metadata[key],
                bundle.display.get(key),
                wanted_formats=None,
                interval=None,
                topic=hint,
            )
            document = passage({**row, **fields})
            if text_sha256(document) == entry["passage_sha256"]:
                break
        else:
            raise ValueError("passage_sha256")
        rebuilt.append((queries[entry["query_index"]], document))
    calls = [
        {
            "query": rebuilt[batch[0]][0],
            "passages": [rebuilt[index][1] for index in batch],
        }
        for batch in value["calls"]
    ]
    return rebuilt, calls
