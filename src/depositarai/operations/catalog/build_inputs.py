"""Describe a sealed catalog and the services that build its index."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.catalog import chunks
from depositarai.operations.metadata_sync import storage


def candidate(report: Mapping[str, Any], revision: str):
    """Return what a build has to know about the catalog of a download."""
    bundle = CatalogBundle.load(
        Path(report["bundle_path"]),
        expected_manifest_sha256=report["manifest_sha256"],
        expected_recipe_version=RECIPE_VERSION,
    )
    return {
        "bundle_id": bundle.bundle_id,
        "catalog_day": datetime.fromtimestamp(
            report["fetched_at"], timezone.utc
        )
        .date()
        .isoformat(),
        "manifest": bundle.manifest_sha256,
        "bundle_path": report["bundle_path"],
        "revision": revision,
        "documents": len(bundle.documents),
        "chunks": sum(
            len(chunks.split(row["content"])) for row in bundle.documents
        ),
        "known_id": bundle.documents[0]["dataset_id"],
    }


def service(
    candidate: Mapping[str, Any],
    *,
    active: Mapping[str, Any] | None,
    state: str | Path,
    password: str | Path,
    ca: str | Path,
    embedding: Mapping[str, Any],
    peers: tuple[str, str],
):
    """Name everything that the build of one index depends on.

    :param active: the catalog whose vectors can be used again, or None
    :param peers: the addresses of the index and of the embedding
    """
    index, model = peers
    return {
        "active": active,
        "index_peer": index,
        "embedding_peer": model,
        "revision": candidate["revision"],
        "project": "opensearch-search",
        "bundle": candidate["bundle_path"],
        "manifest_sha256": candidate["manifest"],
        "state": str(state),
        "password": str(password),
        "ca": str(ca),
        "embedding": embedding,
        "document_count": candidate["documents"],
        "vector_chunk_count": candidate["chunks"],
        "known_id": candidate["known_id"],
    }


def service_context(
    service: Mapping[str, Any], *, expected_recipe_version: int | None = None
):
    """Load the sealed bundle for a caller-verified Kubernetes runtime."""
    return {
        "service": service,
        "plan": service,
        "bundle": CatalogBundle.load(
            storage.real_path(Path(service["bundle"])),
            expected_manifest_sha256=service["manifest_sha256"],
            expected_recipe_version=expected_recipe_version,
        ),
        "embedding": service["embedding"],
        "root": Path(service["state"]),
    }
