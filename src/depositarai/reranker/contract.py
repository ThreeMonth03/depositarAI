"""Shared wire limits and server-owned
metadata projection, without ML imports.
"""

import math
import re
from hashlib import sha256

from depositarai.catalog.resources import validate_resource_context

MODEL_ID = "nvidia/llama-nemotron-rerank-1b-v2"
MODEL_REVISION = "828765652b05bd439c9789d2a6d093db1caa1443"
MODEL_SHA256 = (
    "7d60ff24db62fe6a639c4c6f4aeac3a3b32ed20939ab72a0be4b019c2219e5e0"
)
MAX_CANDIDATES = 20
MAX_REPLAY_CANDIDATES = 2 * MAX_CANDIDATES
MAX_PASSAGE_CHARS = 8192
PASSAGE_VERSION = 1
MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4096
MAX_BATCH_METRICS = MAX_CANDIDATES + 1  # Includes an OOM attempt.
METRICS_HEADER = "X-Reranker-Batch-Metrics-V1"
MODEL_DIGEST_HEADER = "X-Reranker-Model-SHA256"
PROMPT_DIGEST_HEADER = "X-Reranker-Prompt-SHA256"
# The private API and inference containers share the host's monotonic clock.
DEADLINE_HEADER = "X-Reranker-Deadline-Monotonic-Ms"
REQUEST_DEADLINE_S = 8
INFERENCE_BUDGET_S = 6
# Longest wait for the one GPU slot, capped by the request deadline.
LOCK_WAIT_S = 2
# Provisional floor on this model revision's logit. In a 12-query offline
# calibration, queries with relevant datasets peaked at 0.33..11.1, while
# topics absent from the catalog or filtered down to unrelated datasets peaked
# at -4.1..-16.8. Recalibrate with human relevance judgments and whenever
# MODEL_REVISION changes.
RELEVANCE_FLOOR = -2.0


def passage(card):
    """Assemble the versioned ranking passage from a catalog row."""
    # Grounded resource excerpts precede long metadata notes so the independent
    # 512-token tokenizer cap can still retain source content.
    context = []
    resources = card["resource_context"]
    if isinstance(resources, tuple):
        resources = [
            {**row, "columns": list(row["columns"])} for row in resources
        ]
    for resource in validate_resource_context(resources):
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


PROMPT_TEMPLATE = "question:{query} \n \n passage:{document}"


def prompt(query, document):
    return PROMPT_TEMPLATE.format(query=query, document=document)


def validate_request(value):
    if type(value) is not dict or set(value) != {"query", "passages"}:
        raise ValueError("invalid ranking request")
    query, passages = value["query"], value["passages"]
    if type(query) is not str or not 1 <= len(query) <= 512:
        raise ValueError("invalid ranking query")
    if type(passages) is not list or not 1 <= len(passages) <= MAX_CANDIDATES:
        raise ValueError("invalid ranking candidates")
    for text, maximum in [
        (query, 512),
        *((text, MAX_PASSAGE_CHARS) for text in passages),
    ]:
        if (
            type(text) is not str
            or not 1 <= len(text) <= maximum
            or "\x00" in text
        ):
            raise ValueError("invalid ranking text")
        text.encode("utf-8", "strict")
    return query, passages


def text_sha256(text):
    return sha256(text.encode("utf-8")).hexdigest()


PROMPT_SHA256 = text_sha256(PROMPT_TEMPLATE)


def replay_release_id(bundle_id, revision):
    return f"release-{bundle_id[:12]}-{revision[:12]}"


def _hex(value, length):
    return type(value) is str and re.fullmatch(rf"[0-9a-f]{{{length}}}", value)


def reranker_digests(headers):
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


def _validate_replay_query(value):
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


_LEGACY_REPLAY_FIELDS = {
    "bundle_id",
    "catalog_manifest_sha256",
    "model_id",
    "model_revision",
    "passage_version",
    "queries",
    "inputs",
}
REPLAY_FIELDS = _LEGACY_REPLAY_FIELDS | {
    "model_sha256",
    "prompt_sha256",
    "release_id",
    "release_revision",
    "calls",
    "cache_hits",
}


def _validate_replay_fields(value, fields):
    if type(value) is not dict or set(value) != fields:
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


def validate_legacy_replay(value, dataset_ids):
    """Read per-card replay evidence from older traces."""
    _validate_replay_fields(value, _LEGACY_REPLAY_FIELDS)
    _validate_replay_cards(
        value["inputs"], dataset_ids, len(value["queries"]), MAX_CANDIDATES
    )
    _validate_replay_query_usage(value["inputs"], len(value["queries"]))
    return value


def _validate_replay_cards(
    inputs, dataset_ids, query_count, maximum, *, minimum=1
):
    if (
        type(inputs) is not list
        or not minimum <= len(inputs) == len(dataset_ids) <= maximum
        or len(set(dataset_ids)) != len(dataset_ids)
    ):
        raise ValueError("invalid reranker replay coverage")
    for entry, dataset_id in zip(inputs, dataset_ids, strict=True):
        if (
            type(dataset_id) is not str
            or not 1 <= len(dataset_id) <= 128
            or type(entry) is not dict
            or set(entry) != {"dataset_id", "query_index", "passage_sha256"}
            or entry["dataset_id"] != dataset_id
            or type(entry["query_index"]) is not int
            or not 0 <= entry["query_index"] < query_count
            or not _hex(entry["passage_sha256"], 64)
        ):
            raise ValueError("invalid reranker replay card")


class ReplayCoverageError(ValueError):
    """Well-formed replay evidence lacks the expected coverage."""

    def __init__(self, message, *, reason="rerank_candidate_coverage"):
        super().__init__(message)
        self.reason = reason


def _validate_replay_query_usage(inputs, query_count):
    if len({entry["query_index"] for entry in inputs}) != query_count:
        raise ReplayCoverageError("unused reranker replay query")


def check_replay_query_consent(replay, already_recorded):
    """Permit replay text only when the ordinary trace already records it."""
    if any(
        "text" in query and query["text"] not in already_recorded
        for query in replay["queries"]
    ):
        raise ValueError("unconsented reranker replay query")


def _validate_replay_indices(indices, count):
    if any(
        type(index) is not int or not 0 <= index < count for index in indices
    ) or len(set(indices)) != len(indices):
        raise ValueError("invalid reranker replay input indices")


def _validate_replay_calls(calls, cache_hits, inputs):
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


def validate_replay(value, dataset_ids, revision, manifest_sha256):
    """Check the release and the ordered input evidence for each batch."""
    _validate_replay_fields(value, REPLAY_FIELDS)
    if (
        not _hex(value["model_sha256"], 64)
        or not _hex(value["prompt_sha256"], 64)
        or not _hex(value["release_revision"], 40)
        or value["release_revision"] != revision
        or value["release_id"]
        != replay_release_id(value["bundle_id"], revision)
        or value["catalog_manifest_sha256"] != manifest_sha256
    ):
        raise ValueError("invalid reranker replay version identity")
    queries, inputs = value["queries"], value["inputs"]
    if any("text" not in query for query in queries):
        raise ValueError("query_text")
    if type(inputs) is not list or any(
        type(entry) is not dict for entry in inputs
    ):
        raise ValueError("invalid reranker replay inputs")
    input_ids = [entry.get("dataset_id") for entry in inputs]
    if any(type(dataset_id) is not str for dataset_id in input_ids):
        raise ValueError("invalid reranker replay dataset ID")
    _validate_replay_cards(
        inputs, input_ids, len(queries), MAX_REPLAY_CANDIDATES, minimum=0
    )
    # Offline readers can retain coverage gaps once the batch shape is valid.
    _validate_replay_calls(value["calls"], value["cache_hits"], inputs)
    if not inputs or not set(dataset_ids) <= set(input_ids):
        raise ReplayCoverageError("invalid reranker replay coverage")
    _validate_replay_query_usage(inputs, len(queries))
    return value


def _missing_rerank_candidates():
    return ReplayCoverageError("rerank_candidates", reason="rerank_candidates")


def _rerank_candidate_ids(stages):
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
        if (
            type(key) is not str
            or not 1 <= len(key) <= 128
            or key in identifiers
        ):
            raise _missing_rerank_candidates()
        identifiers.add(key)
    return identifiers


def validate_replay_candidates(
    value, dataset_ids, revision, manifest_sha256, *, stages
):
    """Reconcile current or legacy replay with recorded stage candidates."""
    if type(value) is dict and value.keys() == _LEGACY_REPLAY_FIELDS:
        validate_legacy_replay(value, dataset_ids)
    else:
        validate_replay(value, dataset_ids, revision, manifest_sha256)
    return _reconcile_replay_candidates(value, stages)


def _reconcile_replay_candidates(value, stages):
    input_ids = {entry["dataset_id"] for entry in value["inputs"]}
    if input_ids != _rerank_candidate_ids(stages):
        raise ReplayCoverageError("rerank_candidate_coverage")
    return input_ids


def rebuild_replay(value, dataset_ids, bundle, revision, *, stages):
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
    if (
        value["model_id"],
        value["model_revision"],
        value["model_sha256"],
    ) != (MODEL_ID, MODEL_REVISION, MODEL_SHA256):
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
        document = passage(row)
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


def _finite(scores):
    return all(type(s) in (float, int) and math.isfinite(s) for s in scores)


def validate_ranking(value, count):
    """Return the permutation and per-passage scores, or None for a server
    that predates scores.
    """
    if (
        type(value) is not dict
        or set(value) - {"scores"} != {"order", "model_revision"}
        or value["model_revision"] != MODEL_REVISION
    ):
        raise ValueError("invalid ranking response")
    order = value["order"]
    if (
        type(order) is not list
        or len(order) != count
        or any(type(i) is not int for i in order)
        or sorted(order) != list(range(count))
    ):
        raise ValueError("ranking is not a complete permutation")
    scores = value.get("scores")
    if scores is None and "scores" not in value:
        return order, None
    if type(scores) is not list or len(scores) != count or not _finite(scores):
        raise ValueError("invalid ranking scores")
    # The order must be the one the scores imply.
    if order != sorted(range(count), key=lambda i: (-scores[i], i)):
        raise ValueError("ranking order disagrees with scores")
    return order, scores


def validate_order(value, count):
    return validate_ranking(value, count)[0]


def rank_scores(scores):
    if not scores or not _finite(scores):
        raise ValueError("invalid ranking scores")
    # Rounding keeps the response small; the order follows rounded scores so
    # a client can check one against the other.
    rounded = [round(float(s), 4) for s in scores]
    return {
        "order": sorted(range(len(rounded)), key=lambda i: (-rounded[i], i)),
        "scores": rounded,
        "model_revision": MODEL_REVISION,
    }
