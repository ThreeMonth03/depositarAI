"""Load the catalog bundle for a k3s build and list the recipe inputs."""

from __future__ import annotations

from pathlib import Path

from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.catalog import policy
from depositarai.operations.metadata_sync import source as metadata_source
from depositarai.operations.metadata_sync import storage
from depositarai.operations.shared import source_identity

# CI reads these three lists. It reports a change to one of these files as a
# catalog recipe change.
STAGED_FILES = (
    "deploy/config/opensearch/dictionary/mapping.txt",
    "deploy/config/opensearch/dictionary/synonym.txt",
    "deploy/config/opensearch/dictionary/en/stopwords.txt",
    "deploy/config/opensearch/dictionary/en/protwords.txt",
    "deploy/config/opensearch/dictionary/en/stemmer_override.txt",
    "deploy/config/opensearch/dictionary/ja/mapping.txt",
    "deploy/config/opensearch/dictionary/SHA256SUMS",
    "src/depositarai/operations/models/model_source.py",
    "deploy/config/opensearch/opensearch.yml",
    "deploy/config/opensearch/internal_users.yml.in",
    "deploy/config/opensearch/roles.yml",
    "deploy/config/opensearch/roles_mapping.yml",
)
BUILD_FILES = (
    "deploy/docker/opensearch/Dockerfile",
    "deploy/docker/opensearch/.dockerignore",
    "deploy/docker/opensearch/opensearch_healthcheck.py",
)

DATA_FILES = (
    "src/depositarai/catalog/geometry_limits.py",
    "src/depositarai/catalog/spatial.py",
    "src/depositarai/catalog/geo_data/boundaries-0.json.gz.b85",
    "src/depositarai/catalog/geo_data/regions.json",
    "src/depositarai/catalog/geo_data/areas.json",
    "src/depositarai/catalog/build/__init__.py",
    "src/depositarai/catalog/build/__main__.py",
    "src/depositarai/catalog/build/builder.py",
    "src/depositarai/catalog/build/cli.py",
    "src/depositarai/catalog/build/codec.py",
    "src/depositarai/catalog/build/identity.py",
    "src/depositarai/catalog/build/normalize.py",
    "src/depositarai/catalog/regions.py",
    "src/depositarai/catalog/region_data/places.tsv",
    "src/depositarai/catalog/build/policy.py",
    "src/depositarai/catalog/build/snapshot.py",
    "src/depositarai/catalog/build/storage.py",
    "src/depositarai/__init__.py",
    "src/depositarai/private_files.py",
    "src/depositarai/serialization.py",
    "src/depositarai/operations/__init__.py",
    "src/depositarai/operations/shared/__init__.py",
    "src/depositarai/catalog/__init__.py",
    "src/depositarai/catalog/errors.py",
    "src/depositarai/catalog/policy.py",
    "src/depositarai/catalog/codec.py",
    "src/depositarai/catalog/bundle.py",
    "src/depositarai/catalog/formats.py",
    "src/depositarai/catalog/metadata.py",
    "src/depositarai/catalog/resources.py",
    "src/depositarai/operations/shared/private_io.py",
    "src/depositarai/operations/metadata_sync/source.py",
    "src/depositarai/operations/metadata_sync/storage.py",
    "src/depositarai/operations/catalog/backend.py",
    "src/depositarai/operations/catalog/vectors.py",
    "src/depositarai/operations/catalog/writer.py",
    "src/depositarai/operations/catalog/schema.py",
    "src/depositarai/operations/catalog/chunk_boundary.py",
    "src/depositarai/operations/catalog/chunk_unicode.txt",
    "src/depositarai/operations/catalog/transport.py",
    "src/depositarai/transport/http.py",
    "src/depositarai/catalog/embedding.py",
    "src/depositarai/catalog/index_name.py",
    "src/depositarai/operations/catalog/projection.py",
    "src/depositarai/operations/catalog/chunks.py",
    "src/depositarai/operations/catalog/connection.py",
    "src/depositarai/operations/catalog/reuse.py",
    "src/depositarai/operations/catalog/access.py",
    "src/depositarai/planning/index_filters.py",
    "src/depositarai/planning/predicates.py",
)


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
        raise policy.RuntimeError("catalog_shadow_source_mismatch")
    return service_context(service)
