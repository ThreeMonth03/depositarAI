"""What the search API and the reranker agree on, without ML imports.

This file is part of the image of the reranker, so each change builds that
image again. What only the search API needs is in api/shared/rerank_replay.py.
"""

import math
import os
from hashlib import sha256

MODEL_ID = "nvidia/llama-nemotron-rerank-1b-v2"
MODEL_REVISION = "828765652b05bd439c9789d2a6d093db1caa1443"
MODEL_SHA256 = (
    "7d60ff24db62fe6a639c4c6f4aeac3a3b32ed20939ab72a0be4b019c2219e5e0"
)
MAX_CANDIDATES = 20
# This limits the question too. limits.json has the real one, but this image
# doesn't get that file, because each change of it would build the image again.
MAX_PASSAGE_CHARS = 8192
MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4096
MAX_BATCH_METRICS = MAX_CANDIDATES + 1  # Includes an OOM attempt.
METRICS_HEADER = "X-Reranker-Batch-Metrics-V1"
MODEL_DIGEST_HEADER = "X-Reranker-Model-SHA256"
PROMPT_DIGEST_HEADER = "X-Reranker-Prompt-SHA256"
# The private API and inference containers share the host's monotonic clock.
DEADLINE_HEADER = "X-Reranker-Deadline-Monotonic-Ms"
# The chart tells both the reranker and the search API when there is no card,
# because both must use the same time limit.
DEVICE = os.environ.get("RERANKER_DEVICE", "cuda:0")
if DEVICE not in {"cuda:0", "cpu"}:
    raise ValueError("RERANKER_DEVICE: expected cpu or cuda:0")
# The limit for the CPU is a guess. It leaves half of a turn to the others.
REQUEST_DEADLINE_S = 60 if DEVICE == "cpu" else 8
INFERENCE_BUDGET_S = 6
# Longest wait for the one inference slot, capped by the request deadline.
LOCK_WAIT_S = 2

PROMPT_TEMPLATE = "question:{query} \n \n passage:{document}"


def prompt(query, document):
    return PROMPT_TEMPLATE.format(query=query, document=document)


def validate_request(value):
    if type(value) is not dict or set(value) != {"query", "passages"}:
        raise ValueError("invalid ranking request")
    query, passages = value["query"], value["passages"]
    if type(passages) is not list or not 1 <= len(passages) <= MAX_CANDIDATES:
        raise ValueError("invalid ranking candidates")
    for text in (query, *passages):
        if (
            type(text) is not str
            or not 1 <= len(text) <= MAX_PASSAGE_CHARS
            or "\x00" in text
        ):
            raise ValueError("invalid ranking text")
        text.encode("utf-8", "strict")
    return query, passages


def text_sha256(text):
    return sha256(text.encode("utf-8")).hexdigest()


PROMPT_SHA256 = text_sha256(PROMPT_TEMPLATE)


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
