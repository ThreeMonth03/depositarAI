"""Validate Fess's ordered, non-overlapping native chunks and vectors."""

from __future__ import annotations

import hashlib

from search.catalog import embedding
from search.catalog.build.policy import STRING_LIMITS
from search.catalog.codec import EmbeddingIdentity
from search.catalog.embedding import DIMENSIONS as DIMENSIONS
from search.catalog.embedding import valid_vector
from search.operations.catalog import chunk_boundary
from search.operations.shared import private_io

MAX_CONTENT_CHARACTERS = STRING_LIMITS["fess_content"]
PROFILE = {
    "chunker.name": "length",
    "length.chunk_size": "800",
    "length.overlap": "0",
    "length.boundary.enabled": "true",
    "length.boundary.lookback_percent": "20",
    "length.boundary.lookahead_percent": "5",
    "max_chunks_per_document": "1000",
}
MAX_CHUNKS = int(PROFILE["max_chunks_per_document"])
JAVA_OPTIONS = tuple(
    "-Dfess.system.content_chunker." + key + "=" + value
    for key, value in PROFILE.items()
)


def embedding_identity(compose):
    """Bind the writer's model and document input parameters."""
    inputs = {
        "document_template": embedding.DOCUMENT_TEMPLATE,
        "chunks": PROFILE,
    }
    return EmbeddingIdentity(
        embedding.MODEL,
        embedding.catalog_manifest(compose),
        hashlib.sha256(private_io.canonical(inputs)).hexdigest(),
    )


def split(original_content):
    """Produce ordered chunks under the pinned UTF-16 length profile."""
    if (
        type(original_content) is not str
        or not 1 <= len(original_content) <= MAX_CONTENT_CHARACTERS
    ):
        raise ValueError("catalog_chunk_content_invalid")
    original_content.encode("utf-8", "strict")
    values = chunk_boundary.split(original_content, max_chunks=MAX_CHUNKS + 1)
    if not 1 <= len(values) <= MAX_CHUNKS:
        raise ValueError("catalog_chunk_content_invalid")
    return values


def validate(content_chunks, vectors, original_content):
    """Copy aligned native arrays whose text exactly reproduces the sealed
    input.

    The fixed Fess length-chunker profile has zero overlap and preserves every
    character. Direct builds and donor admission also check exact boundaries.
    """
    if (
        type(original_content) is not str
        or not 1 <= len(original_content) <= MAX_CONTENT_CHARACTERS
        or type(content_chunks) is not list
        or not 1 <= len(content_chunks) <= MAX_CHUNKS
        or any(type(text) is not str or not text for text in content_chunks)
        or sum(len(text) for text in content_chunks) != len(original_content)
        or "".join(content_chunks) != original_content
    ):
        raise ValueError("catalog_chunk_content_invalid")
    try:
        original_content.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("catalog_chunk_content_invalid") from None
    if type(vectors) is not list or len(vectors) != len(content_chunks):
        raise ValueError("catalog_chunk_vectors_invalid")
    copied = []
    for item in vectors:
        vector = item.get("vector") if type(item) is dict else None
        if (
            type(item) is not dict
            or set(item) != {"vector"}
            or type(vector) is not list
            or not valid_vector(vector)
        ):
            raise ValueError("catalog_chunk_vectors_invalid")
        copied.append({"vector": list(vector)})
    return {"content": list(content_chunks), "content_chunk_vector": copied}


def digest(payload):
    """Hash a validated native payload, binding text boundaries to vector
    order."""
    return hashlib.sha256(private_io.canonical(payload)).hexdigest()
