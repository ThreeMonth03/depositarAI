"""Shared wire limits and server-owned
metadata projection, without ML imports.
"""

import math

from search.catalog.resources import validate_resource_context

MODEL_ID = "nvidia/llama-nemotron-rerank-1b-v2"
MODEL_REVISION = "828765652b05bd439c9789d2a6d093db1caa1443"
MAX_CANDIDATES = 20
MAX_PASSAGE_CHARS = 8192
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
    # Grounded resource excerpts precede long metadata notes so the independent
    # 512-token tokenizer cap can still retain source content.
    context = []
    for resource in validate_resource_context(card["resource_context"]):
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
