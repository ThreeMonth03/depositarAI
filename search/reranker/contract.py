"""Shared wire limits and server-owned
metadata projection, without ML imports.
"""

from hashlib import sha256
import math
import re

from search.catalog.resources import validate_resource_context

MODEL_ID = "nvidia/llama-nemotron-rerank-1b-v2"
MODEL_REVISION = "828765652b05bd439c9789d2a6d093db1caa1443"
MAX_CANDIDATES = 20
MAX_PASSAGE_CHARS = 8192
PASSAGE_VERSION = 1
MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4096
REQUEST_DEADLINE_S = 8
INFERENCE_BUDGET_S = 6
# Longest wait for the one GPU slot before the reranker answers busy. With
# the inference budget it fits the request deadline, so a request admitted
# after waiting still gets its ranking before the API stops listening.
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


def prompt(query, document):
    return f"question:{query} \n \n passage:{document}"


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


def _hex(value, length):
    return type(value) is str and re.fullmatch(rf"[0-9a-f]{{{length}}}", value)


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


def validate_replay(value, dataset_ids):
    """Check the identity and compact per-card evidence in display order."""
    if type(value) is not dict or set(value) != {
        "bundle_id",
        "catalog_manifest_sha256",
        "model_id",
        "model_revision",
        "passage_version",
        "queries",
        "inputs",
    }:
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
    queries, inputs = value["queries"], value["inputs"]
    if type(queries) is not list or not 1 <= len(queries) <= 2:
        raise ValueError("invalid reranker replay queries")
    for query in queries:
        _validate_replay_query(query)
    if len({query["sha256"] for query in queries}) != len(queries):
        raise ValueError("duplicate reranker replay queries")
    _validate_replay_cards(inputs, dataset_ids, len(queries))
    return value


def _validate_replay_cards(inputs, dataset_ids, query_count):
    if (
        type(inputs) is not list
        or not 1 <= len(inputs) == len(dataset_ids) <= MAX_CANDIDATES
        or len(set(dataset_ids)) != len(dataset_ids)
    ):
        raise ValueError("invalid reranker replay coverage")
    used = set()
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
        used.add(entry["query_index"])
    if len(used) != query_count:
        raise ValueError("unused reranker replay query")


def check_replay_query_consent(replay, already_recorded):
    """Permit replay text only when the ordinary trace already records it."""
    if any(
        "text" in query and query["text"] not in already_recorded
        for query in replay["queries"]
    ):
        raise ValueError("unconsented reranker replay query")


def rebuild_replay(value, dataset_ids, bundle):
    """Rebuild the exact displayed query/passage pairs from a sealed bundle.

    Return pairs in display order. The caller uses the recorded model identity
    to select the reranker. Missing text or a digest mismatch prevents replay.
    """
    validate_replay(value, dataset_ids)
    if (
        bundle is None
        or bundle.bundle_id != value["bundle_id"]
        or bundle.manifest_sha256 != value["catalog_manifest_sha256"]
    ):
        raise ValueError("catalog_identity")
    if value["passage_version"] != PASSAGE_VERSION:
        raise ValueError("passage_version")
    documents = {
        row["dataset_id"]: row
        for row in bundle.documents
        if row["dataset_id"] in dataset_ids
    }
    rebuilt = []
    for entry in value["inputs"]:
        row = documents.get(entry["dataset_id"])
        if row is None:
            raise ValueError("catalog_dataset")
        document = passage(row)
        if text_sha256(document) != entry["passage_sha256"]:
            raise ValueError("passage_sha256")
        query = value["queries"][entry["query_index"]].get("text")
        if query is None:
            raise ValueError("query_text")
        rebuilt.append((query, document))
    return rebuilt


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
