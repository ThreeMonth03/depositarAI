"""What the reranker reads of a dataset, and the record to ask it again.

The search API puts both together. The website, the shared searches and the
quality checks read the record. The reranker needs neither, so a change here
doesn't build its image again.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from depositarai.catalog.formats import format_labels
from depositarai.catalog.resources import card_resources
from depositarai.reranker.contract import (
    MAX_CANDIDATES,
    MAX_PASSAGE_CHARS,
    MODEL_DIGEST_HEADER,
    MODEL_DIGESTS,
    MODEL_ID,
    MODEL_REVISION,
    PROMPT_DIGEST_HEADER,
    PROMPT_SHA256,
    text_sha256,
    validate_request,
)

MAX_REPLAY_CANDIDATES = 2 * MAX_CANDIDATES
PASSAGE_VERSION = 1


def passage(card: Mapping[str, Any]):
    """Assemble the versioned ranking passage from a catalog row."""
    # Grounded resource excerpts precede long metadata notes so the independent
    # 512-token tokenizer cap can still retain source content.
    context = []
    for resource in card_resources(card["resource_context"]):
        context.append(
            "Resource: " + resource["name"] + " (" + resource["format"] + ")"
        )
        if resource["columns"]:
            context.append("CSV columns: " + ", ".join(resource["columns"]))
        if resource["excerpt"]:
            context.append("PDF excerpt: " + resource["excerpt"])
    return "\n".join(
        [
            "Title: " + card["title"],
            *context,
            "Formats: " + ", ".join(card["resource_formats"]),
            "Tags: " + ", ".join(card["tags"]),
            "Organization: " + card["organization_title"],
            "Description: " + card["notes"],
        ]
    )[:MAX_PASSAGE_CHARS]


def replay_release_id(bundle_id: str, revision: str):
    return f"release-{bundle_id[:12]}-{revision[:12]}"


def _hex(value: object, length: int):
    return type(value) is str and re.fullmatch(rf"[0-9a-f]{{{length}}}", value)


def reranker_digests(headers: Iterable[tuple[str, str]]):
    """Read bounded version metadata from a successful reranker reply."""
    digests = []
    for header in (MODEL_DIGEST_HEADER, PROMPT_DIGEST_HEADER):
        values = [
            value for key, value in headers if key.lower() == header.lower()
        ]
        if len(values) != 1 or not _hex(values[0], 64):
            return None
        digests.append(values[0])
    return digests


def _validate_replay_query(value: Any):
    if (
        type(value) is not dict
        or set(value) - {"text"} != {"sha256"}
        or not _hex(value["sha256"], 64)
    ):
        raise ValueError("invalid reranker replay query")
    if "text" in value:
        text, _ = validate_request({"query": value["text"], "passages": ["x"]})
        if text_sha256(text) != value["sha256"]:
            raise ValueError("invalid reranker replay query digest")


REPLAY_FIELDS = {
    "bundle_id",
    "catalog_manifest_sha256",
    "model_id",
    "model_revision",
    "passage_version",
    "queries",
    "inputs",
    "model_sha256",
    "prompt_sha256",
    "release_id",
    "release_revision",
    "calls",
    "cache_hits",
}


def _validate_replay_fields(value: Any):
    if type(value) is not dict or set(value) != REPLAY_FIELDS:
        raise ValueError("invalid reranker replay fields")
    if (
        not _hex(value["bundle_id"], 64)
        or not _hex(value["catalog_manifest_sha256"], 64)
        or type(value["model_id"]) is not str
        or not re.fullmatch(r"[!-~]{1,256}", value["model_id"])
        or not _hex(value["model_revision"], 40)
        or type(value["passage_version"]) is not int
        or value["passage_version"] < 1
    ):
        raise ValueError("invalid reranker replay identity")
    queries = value["queries"]
    if type(queries) is not list or not 1 <= len(queries) <= 2:
        raise ValueError("invalid reranker replay queries")
    for query in queries:
        _validate_replay_query(query)
    if len({query["sha256"] for query in queries}) != len(queries):
        raise ValueError("duplicate reranker replay queries")


def _valid_dataset_id(value: Any):
    return type(value) is str and 1 <= len(value) <= 128


def _validate_replay_cards(inputs: Any, query_count: int):
    if type(inputs) is not list or any(
        type(entry) is not dict for entry in inputs
    ):
        raise ValueError("invalid reranker replay inputs")
    ids = [entry.get("dataset_id") for entry in inputs]
    if any(type(key) is not str for key in ids):
        raise ValueError("invalid reranker replay dataset ID")
    if len(ids) > MAX_REPLAY_CANDIDATES or len(set(ids)) != len(ids):
        raise ValueError("invalid reranker replay coverage")
    for entry in inputs:
        if (
            not _valid_dataset_id(entry["dataset_id"])
            or set(entry) != {"dataset_id", "query_index", "passage_sha256"}
            or type(entry["query_index"]) is not int
            or not 0 <= entry["query_index"] < query_count
            or not _hex(entry["passage_sha256"], 64)
        ):
            raise ValueError("invalid reranker replay card")
    return set(ids)


class ReplayCoverageError(ValueError):
    """Well-formed replay evidence lacks the expected coverage."""

    def __init__(
        self, message: str, *, reason: str = "rerank_candidate_coverage"
    ):
        super().__init__(message)
        self.reason = reason


def _validate_replay_query_usage(
    inputs: Sequence[Mapping[str, Any]], query_count: int
):
    if len({entry["query_index"] for entry in inputs}) != query_count:
        raise ReplayCoverageError("unused reranker replay query")


def _validate_replay_indices(indices: Sequence[Any], count: int):
    if any(
        type(index) is not int or not 0 <= index < count for index in indices
    ) or len(set(indices)) != len(indices):
        raise ValueError("invalid reranker replay input indices")


def _validate_replay_calls(
    calls: Any, cache_hits: Any, inputs: Sequence[Mapping[str, Any]]
):
    if type(calls) is not list or len(calls) > len(inputs):
        raise ValueError("invalid reranker replay calls")
    if type(cache_hits) is not list or len(cache_hits) > len(inputs):
        raise ValueError("invalid reranker replay cache hits")
    _validate_replay_indices(cache_hits, len(inputs))
    seen = set(cache_hits)
    for call in calls:
        if type(call) is not list or not 1 <= len(call) <= MAX_CANDIDATES:
            raise ValueError("invalid reranker replay batch")
        _validate_replay_indices(call, len(inputs))
        if (
            not seen.isdisjoint(call)
            or len({inputs[index]["query_index"] for index in call}) != 1
        ):
            raise ValueError("invalid reranker replay batch inputs")
        seen.update(call)
    if len(seen) != len(inputs):
        raise ValueError("incomplete reranker replay input coverage")


def validate_replay(
    value: Any,
    dataset_ids: Sequence[str | None],
    revision: str | None,
    manifest_sha256: str | None,
):
    """Check the release and the ordered input evidence for each batch."""
    _validate_replay_fields(value)
    if (
        not _hex(value["model_sha256"], 64)
        or not _hex(value["prompt_sha256"], 64)
        or not _hex(value["release_revision"], 40)
        or revision is None
        or value["release_revision"] != revision
        or value["release_id"]
        != replay_release_id(value["bundle_id"], revision)
        or value["catalog_manifest_sha256"] != manifest_sha256
    ):
        raise ValueError("invalid reranker replay version identity")
    queries, inputs = value["queries"], value["inputs"]
    if any("text" not in query for query in queries):
        raise ValueError("query_text")
    input_ids = _validate_replay_cards(inputs, len(queries))
    # Offline readers can retain coverage gaps once the batch shape is valid.
    _validate_replay_calls(value["calls"], value["cache_hits"], inputs)
    if not inputs or not set(dataset_ids) <= input_ids:
        raise ReplayCoverageError("invalid reranker replay coverage")
    _validate_replay_query_usage(inputs, len(queries))
    return value


def _missing_rerank_candidates():
    return ReplayCoverageError("rerank_candidates", reason="rerank_candidates")


def _rerank_candidate_ids(stages: Any):
    if type(stages) is not dict or (
        type(stages.get("status")) is not dict
        or stages["status"].get("rerank") != "executed"
    ):
        raise _missing_rerank_candidates()
    candidates = stages.get("rerank")
    if (
        type(candidates) is not list
        or not 1 <= len(candidates) <= MAX_REPLAY_CANDIDATES
    ):
        raise _missing_rerank_candidates()
    identifiers = set()
    for row in candidates:
        key = row.get("dataset_id") if type(row) is dict else None
        if not _valid_dataset_id(key) or key in identifiers:
            raise _missing_rerank_candidates()
        identifiers.add(key)
    return identifiers


def validate_replay_candidates(
    value: Any,
    dataset_ids: Sequence[str | None],
    revision: str | None,
    manifest_sha256: str | None,
    *,
    stages: Any,
):
    """Reconcile the replay with the recorded stage candidates."""
    validate_replay(value, dataset_ids, revision, manifest_sha256)
    return _reconcile_replay_candidates(value, stages)


def _reconcile_replay_candidates(value: Mapping[str, Any], stages: Any):
    input_ids = {entry["dataset_id"] for entry in value["inputs"]}
    if input_ids != _rerank_candidate_ids(stages):
        raise ReplayCoverageError("rerank_candidate_coverage")
    return input_ids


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
    validate_replay(value, dataset_ids, revision, bundle.manifest_sha256)
    if value["passage_version"] != PASSAGE_VERSION:
        raise ValueError("passage_version")
    if (value["model_id"], value["model_revision"]) != (
        MODEL_ID,
        MODEL_REVISION,
    ) or value["model_sha256"] not in MODEL_DIGESTS.values():
        raise ValueError("model_identity")
    if value["prompt_sha256"] != PROMPT_SHA256:
        raise ValueError("prompt_identity")
    input_ids = _reconcile_replay_candidates(value, stages)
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
