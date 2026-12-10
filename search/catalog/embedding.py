"""Bounded Ollama wire protocol and shared model identity."""

import json
import math

from search.serialization import strict_json
from search.transport.http import HTTPRequest


MODEL = "granite-embedding:278m"
MODEL_DIGEST = (
    "1a37926bf842899cbf90583e3932f3820548716d9d07661ba622199ffe95c552"
)
DIMENSIONS = 768
MAX_EMBED_INPUTS = 128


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
