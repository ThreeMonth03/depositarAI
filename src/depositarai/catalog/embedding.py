"""Bounded Ollama wire protocol and shared model identity."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.serialization import strict_json
from depositarai.transport.http import HTTPRequest, HTTPTransport

ORIGINAL_MODEL = "embeddinggemma-2:270m-q8-local"
ORIGINAL_DIGEST = (
    "3b190e632ef8093f7118dff7c98d8575e1a8fa70e133e86bf74e77b666f2df31"
)
MODEL = ORIGINAL_MODEL
MODEL_DIGEST = ORIGINAL_DIGEST
WEIGHTS_DIGEST = (
    "2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135"
)
# Our own training of this model. A site chooses it with the setting
# identity.embeddingManifest, and its index must have the same vectors.
R07_MODEL_DIGEST = (
    "4069ae9b7c907a15b61f04f33491804583c546d81fd829720114b02ae2a2ad20"
)
R07_WEIGHTS_DIGEST = (
    "2751717b7c04c22bc7f67c16aaec05388d71aa3b43f08398e8cf5cb9755c9d6f"
)
CATALOG_MANIFEST = "x-depositar-embedding-manifest-sha256"
API_MANIFEST = "SEARCH_API_EMBEDDING_MANIFEST_SHA256"
DIMENSIONS = 768
MAX_THREADS = 8
QUERY_PREFIX = "task: search result | query: "
DOCUMENT_TEMPLATE = "title: {title} | text: {content}"


CATALOG_MISMATCH = "catalog_embedding_mismatch"


def is_known(digest: str):
    return digest in (MODEL_DIGEST, R07_MODEL_DIGEST)


def catalog_manifest(settings: Mapping[str, str]):
    return settings.get(CATALOG_MANIFEST, MODEL_DIGEST)


def document_text(title: str, content: str):
    return DOCUMENT_TEMPLATE.format(title=title or "none", content=content)


def request_payload(texts: Sequence[str], *, truncate: bool):
    # With more threads than cores, they wait for each other: a question then
    # takes four seconds instead of 0.03. The model runs on this machine too.
    threads = min(MAX_THREADS, os.cpu_count() or 1)
    return {
        "model": MODEL,
        "input": texts,
        "truncate": truncate,
        "options": {"num_gpu": 0, "num_thread": threads},
    }


def json_request(
    transport: HTTPTransport,
    url: str,
    payload: Mapping[str, Any] | None = None,
    *,
    timeout: float,
    headers: Sequence[tuple[str, str]] = (),
):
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


def verify_model(tags: Any, expected: str | None = None):
    if expected is None:
        expected = MODEL_DIGEST
    models = tags.get("models") if type(tags) is dict else None
    if (
        not is_known(expected)
        or type(models) is not list
        or [
            item.get("digest")
            for item in models
            if type(item) is dict and item.get("name") == MODEL
        ]
        != [expected]
    ):
        raise ValueError("embedding identity mismatch")


def finite(number: Any):
    if type(number) not in {int, float}:
        return False
    try:
        return math.isfinite(number)
    except OverflowError:
        return False


def valid_vector(vector: Any):
    return (
        type(vector) is list
        and len(vector) == DIMENSIONS
        and all(finite(number) for number in vector)
        and any(vector)
    )


def decode(data: Any, count: int):
    vectors = data.get("embeddings") if type(data) is dict else None
    if (
        type(vectors) is not list
        or data.get("model") != MODEL
        or len(vectors) != count
        or not all(map(valid_vector, vectors))
    ):
        raise ValueError("embedding response mismatch")
    return vectors
