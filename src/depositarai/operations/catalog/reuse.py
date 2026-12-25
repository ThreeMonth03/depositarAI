"""Reuse document vectors from the index that the site is serving."""

from __future__ import annotations

from pathlib import Path

from depositarai import private_io
from depositarai.catalog import embedding
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog import chunks, schema, verify_projection
from depositarai.operations.catalog.errors import CatalogBuildError
from depositarai.serialization import strict_json

# 3,699 datasets needed 262 MiB in December 2026.
MAX_EXPORT_BYTES = 4 * 1024**3


def _require(condition):
    if not condition:
        raise CatalogBuildError("catalog_vector_reuse_evidence_invalid")


def _direct_profile(compose):
    ollama = compose["services"]["ollama-embedding"]
    return {
        "schema_version": 2,
        "model": embedding.MODEL,
        "model_manifest_sha256": embedding.catalog_manifest(compose),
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


def routed_lookup(client, candidate, active, current_identity):
    """Reuse verified vectors from the last write-blocked routed generation.

    Return the lookup and the number of unchanged datasets above the limit.
    """
    bundle = CatalogBundle.load(
        Path(active["bundle_path"]),
        expected_manifest_sha256=active["manifest"],
    )
    if bundle.embedding_identity not in (None, current_identity):
        return (lambda *_: None), 0
    index = catalog_index(bundle.bundle_id, active.get("generation"))
    settings = verify_projection._ok(client, "GET", "/" + index)[index][
        "settings"
    ]
    _require(schema._settings(settings["index"]).get("blocks.write") == "true")
    targets = {row["dataset_id"]: row for row in candidate.documents}
    titles = {row["dataset_id"]: row["title"] for row in bundle.documents}
    cache, stored_bytes, over_limit = {}, 0, 0

    def capture(identifier, original, content, vectors):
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

    def load(identifier, content):
        raw = cache.get(identifier)
        if raw is not None:
            value = strict_json(raw)
            if value["content"] == content:
                return value["content_chunk_vector"]
        return None

    return load, over_limit
