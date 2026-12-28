"""Reuse document vectors from the index that the site is serving."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog import embedding
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.codec import EmbeddingIdentity
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog import chunks, schema, verify_projection
from depositarai.operations.catalog.errors import CatalogBuildError
from depositarai.serialization import strict_json

from .transport import OpenSearchClient

# 3,699 datasets needed 262 MiB in December 2026.
MAX_EXPORT_BYTES = 4 * 1024**3


def _require(condition: bool):
    if not condition:
        raise CatalogBuildError("catalog_vector_reuse_evidence_invalid")


def _direct_profile(settings: Mapping[str, Any]):
    ollama = settings["services"]["ollama-embedding"]
    return {
        "schema_version": 2,
        "model": embedding.MODEL,
        "model_manifest_sha256": embedding.catalog_manifest(settings),
        "dimensions": embedding.DIMENSIONS,
        "native_chunk_profile": chunks.PROFILE,
        "boundary_recipe": "fess-15.8.0-temurin-21",
        "request": {
            "truncate": True,
            "document_template": embedding.DOCUMENT_TEMPLATE,
            "query_prefix": embedding.QUERY_PREFIX,
        },
        "embedding_image": ollama["image"],
        "embedding_environment": {
            key: value
            for key, value in ollama["environment"].items()
            if key != "OLLAMA_HOST"
        },
    }


def _require_write_block(client: OpenSearchClient, index: str):
    verify_projection.require_index(index)
    settings = verify_projection.request_object(client, "GET", "/" + index)[
        index
    ]["settings"]
    _require(schema._settings(settings["index"]).get("blocks.write") == "true")


def verify_stored_inventory(
    client: OpenSearchClient, bundle: CatalogBundle, index: str
):
    """Read the identities of a sealed index without loading its vectors."""
    _require_write_block(client, index)
    verify_projection.verify_inventory(client, bundle, index)


def routed_lookup(
    client: OpenSearchClient,
    candidate: CatalogBundle,
    active: Mapping[str, Any],
    current_identity: EmbeddingIdentity,
):
    """Reuse verified vectors from the last write-blocked routed generation.

    Return the lookup and the number of unchanged datasets above the limit.
    """
    bundle = CatalogBundle.load(
        Path(active["bundle_path"]),
        expected_manifest_sha256=active["manifest"],
    )
    recorded = bundle.embedding_identity
    # A query-only change does not change the stored document vectors.
    if isinstance(recorded, EmbeddingIdentity):
        recorded = recorded._replace(
            query_prefix=current_identity.query_prefix
        )
    if not chunks.matches_build(recorded, current_identity):
        return (lambda *_: None), 0
    index = catalog_index(bundle.bundle_id, active.get("generation"))
    _require_write_block(client, index)
    targets = {row["dataset_id"]: row for row in candidate.documents}
    titles = {row["dataset_id"]: row["title"] for row in bundle.documents}
    cache, stored_bytes, over_limit = {}, 0, 0

    def capture(
        identifier: str,
        original: str,
        content: list[str],
        vectors: list[dict[str, Any]],
    ):
        nonlocal stored_bytes, over_limit
        target = targets.get(identifier)
        if (
            target
            and target["title"] == titles[identifier]
            and target["content"] == original
        ):
            raw = private_io.canonical(
                {"content": content, "content_chunk_vector": vectors}
            )
            if stored_bytes + len(raw) <= MAX_EXPORT_BYTES:
                cache[identifier] = raw
                stored_bytes += len(raw)
            else:
                over_limit += 1

    proof = verify_projection.verify_vectors(
        client, bundle, index, capture=capture
    )
    _require(proof["vectors_sha256"] == active["vectors_sha256"])

    def load(identifier: str, content: list[str]):
        raw = cache.get(identifier)
        if raw is not None:
            value = strict_json(raw)
            if value["content"] == content:
                return value["content_chunk_vector"]
        return None

    return load, over_limit
