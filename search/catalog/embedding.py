"""Bounded Ollama wire protocol and shared model identity."""

import json
import math

from search.serialization import strict_json
from search.transport.http import HTTPRequest


MODEL = "embeddinggemma-2:270m-q8-local"
MODEL_DIGEST = (
    "3b190e632ef8093f7118dff7c98d8575e1a8fa70e133e86bf74e77b666f2df31"
)
WEIGHTS_DIGEST = (
    "2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135"
)
IMAGE = (
    "ollama/ollama:0.40.21@sha256:"
    "8079c3b9ed3c128e1eb2f5f59157f5ad895b7050eb8a9fcd4c06f496b282c3fd"
)
DIMENSIONS = 768
MAX_EMBED_INPUTS = 128
QUERY_PREFIX = "task: search result | query: "
DOCUMENT_TEMPLATE = "title: {title} | text: {content}"


def document_text(title, content):
    return DOCUMENT_TEMPLATE.format(title=title or "none", content=content)


def request_payload(texts, *, truncate):
    return {
        "model": MODEL,
        "input": texts,
        "truncate": truncate,
        "options": {"num_gpu": 0, "num_thread": 8},
    }


def json_request(transport, url, payload=None, *, timeout, headers=()):
    body = (
        json.dumps(payload, allow_nan=False).encode()
        if payload is not None
        else None
    )
    if body is not None and len(body) > 2 * 1024**2:
        raise ValueError("embedding request size exceeded")
    response = transport.send(
        HTTPRequest(
            "POST" if body is not None else "GET",
            url,
            (("Content-Type", "application/json"), *headers),
            body,
        ),
        timeout=timeout,
        max_bytes=2 * 1024**2,
    )
    if response.status != 200 or response.url != url:
        raise ValueError("index dependency unavailable")
    return strict_json(response.body)


def verify_model(tags):
    models = tags.get("models") if type(tags) is dict else None
    if type(models) is not list or [
        item.get("digest")
        for item in models
        if type(item) is dict and item.get("name") == MODEL
    ] != [MODEL_DIGEST]:
        raise ValueError("embedding identity mismatch")


def finite(number):
    if type(number) not in {int, float}:
        return False
    try:
        return math.isfinite(number)
    except OverflowError:
        return False


def valid_vector(vector):
    return (
        type(vector) is list
        and len(vector) == DIMENSIONS
        and all(finite(number) for number in vector)
        and any(vector)
    )


def decode(data, count):
    vectors = data.get("embeddings") if type(data) is dict else None
    if (
        type(vectors) is not list
        or data.get("model") != MODEL
        or len(vectors) != count
        or not all(map(valid_vector, vectors))
    ):
        raise ValueError("embedding response mismatch")
    return vectors
