"""Load the catalog bundle for a k3s build."""

from __future__ import annotations

from pathlib import Path

from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.catalog import errors
from depositarai.operations.metadata_sync import source as metadata_source
from depositarai.operations.metadata_sync import storage
from depositarai.operations.shared import source_identity


def service_context(service, *, expected_recipe_version: int | None = None):
    """Load the sealed bundle for a caller-verified Kubernetes runtime."""
    return {
        "service": service,
        "plan": service,
        "bundle": CatalogBundle.load(
            storage.real_path(Path(service["bundle"])),
            expected_manifest_sha256=service["manifest_sha256"],
            expected_recipe_version=expected_recipe_version,
        ),
        "compose": service["embedding"],
        "root": Path(service["state"]),
    }


def prepare(*, repo_root, existing_service):
    """Verify the mounted source and load the bundle for a Kubernetes Job."""
    with existing_service.open("rb") as stream:
        service = metadata_source.strict_json(stream.read(16385))
    if not source_identity.verify_archive_revision(
        repo_root, service["revision"], service["source_archive_sha256"]
    ):
        raise errors.CatalogBuildError("catalog_shadow_source_mismatch")
    return service_context(service)
