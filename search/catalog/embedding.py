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
C1_MODEL_DIGEST = (
    "009082b0cb5ee99f639fe3a2d8fe3debc678bef976e8e51b6d4be2b1d973b94b"
)
C1_WEIGHTS_DIGEST = (
    "6d0616c670b26201d9657267222a52a4abb09bad03f2c83d7e1ee080b84431f9"
)
C1_TREE_DIGEST = (
    "328d242e51c94d1e607086fb80b73c4bc8b3fdb72ca1be442102735962e741ea"
)
C2_CHUNK_MODEL_DIGEST = (
    "96526196e3a24fe24b11f1478c1adece82553f6d69463f4ccc3d8044a3bb6d27"
)
C2_CHUNK_WEIGHTS_DIGEST = (
    "ef367a92a95529789b823cf4a4b60ea15ff59dcf702039f9ebd463effbd7e0cb"
)
C2_CHUNK_TREE_DIGEST = (
    "53bd24ab05d36faa02a974d26fada10949458a3847ab91c25bada7126a7187a4"
)
CANDIDATE_MODEL_DIGESTS = (C1_MODEL_DIGEST, C2_CHUNK_MODEL_DIGEST)
CATALOG_MANIFEST = "x-depositar-embedding-manifest-sha256"
API_MANIFEST = "SEARCH_API_EMBEDDING_MANIFEST_SHA256"
IMAGE = (
    "ollama/ollama:0.40.21@sha256:"
    "8079c3b9ed3c128e1eb2f5f59157f5ad895b7050eb8a9fcd4c06f496b282c3fd"
)
DIMENSIONS = 768
DEFAULT_NUM_THREADS = 8
MAX_EMBED_INPUTS = 128
QUERY_PREFIX = "task: search result | query: "
DOCUMENT_TEMPLATE = "title: {title} | text: {content}"


def manifest_digest(tree_digest):
    candidates = {
        C1_TREE_DIGEST: C1_MODEL_DIGEST,
        C2_CHUNK_TREE_DIGEST: C2_CHUNK_MODEL_DIGEST,
    }
    return candidates.get(tree_digest, MODEL_DIGEST)


def configured_manifest(config):
    if config.model_volume is None:
        return MODEL_DIGEST
    return manifest_digest(config.model_digests.embedding)


def catalog_manifest(compose):
    return compose.get(CATALOG_MANIFEST, MODEL_DIGEST)


def api_environment(digest):
    return {API_MANIFEST: digest} if digest in CANDIDATE_MODEL_DIGESTS else {}


def document_text(title, content):
    return DOCUMENT_TEMPLATE.format(title=title or "none", content=content)


def request_payload(texts, *, truncate, num_thread=DEFAULT_NUM_THREADS):
    return {
        "model": MODEL,
        "input": texts,
        "truncate": truncate,
        "options": {"num_gpu": 0, "num_thread": num_thread},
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


def verify_model(tags, expected=None):
    if expected is None:
        expected = MODEL_DIGEST
    models = tags.get("models") if type(tags) is dict else None
    if (
        expected not in (MODEL_DIGEST, *CANDIDATE_MODEL_DIGESTS)
        or type(models) is not list
        or [
            item.get("digest")
            for item in models
            if type(item) is dict and item.get("name") == MODEL
        ]
        != [expected]
    ):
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
