"""Load the catalog bundle for a k3s build and list the recipe inputs."""

from __future__ import annotations

from pathlib import Path

from search.catalog.bundle import CatalogBundle
from search.operations.catalog import policy
from search.operations.metadata import source as metadata_source
from search.operations.metadata import storage
from search.operations.shared import source_identity

# CI reads these three lists. It reports a change to one of these files as a
# catalog recipe change, and the formatter leaves the files alone.
STAGED_FILES = (
    "deploy/config/opensearch/dictionary/mapping.txt",
    "deploy/config/opensearch/dictionary/synonym.txt",
    "deploy/config/opensearch/dictionary/en/stopwords.txt",
    "deploy/config/opensearch/dictionary/en/protwords.txt",
    "deploy/config/opensearch/dictionary/en/stemmer_override.txt",
    "deploy/config/opensearch/dictionary/ja/mapping.txt",
    "deploy/config/opensearch/dictionary/SHA256SUMS",
    "search/operations/models/model_source.py",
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
    "search/catalog/geometry_limits.py",
    "search/catalog/spatial.py",
    "search/catalog/geo_data/boundaries-0.json.gz.b85",
    "search/catalog/geo_data/regions.json",
    "search/catalog/geo_data/areas.json",
    "search/catalog/build/__init__.py",
    "search/catalog/build/__main__.py",
    "search/catalog/build/builder.py",
    "search/catalog/build/cli.py",
    "search/catalog/build/codec.py",
    "search/catalog/build/identity.py",
    "search/catalog/build/normalize.py",
    "search/catalog/regions.py",
    "search/catalog/region_data/places.tsv",
    "search/catalog/build/policy.py",
    "search/catalog/build/snapshot.py",
    "search/catalog/build/storage.py",
    "search/__init__.py",
    "search/private_files.py",
    "search/serialization.py",
    "search/operations/__init__.py",
    "search/operations/shared/__init__.py",
    "search/catalog/__init__.py",
    "search/catalog/errors.py",
    "search/catalog/policy.py",
    "search/catalog/codec.py",
    "search/catalog/bundle.py",
    "search/catalog/formats.py",
    "search/catalog/metadata.py",
    "search/catalog/resources.py",
    "search/operations/shared/private_io.py",
    "search/operations/metadata/source.py",
    "search/operations/metadata/storage.py",
    "search/operations/catalog/backend.py",
    "search/operations/catalog/vectors.py",
    "search/operations/catalog/writer.py",
    "search/operations/catalog/schema.py",
    "search/operations/catalog/chunk_boundary.py",
    "search/operations/catalog/chunk_unicode.txt",
    "search/operations/catalog/transport.py",
    "search/transport/http.py",
    "search/catalog/embedding.py",
    "search/catalog/index_name.py",
    "search/operations/catalog/projection.py",
    "search/operations/catalog/chunks.py",
    "search/operations/catalog/connection.py",
    "search/operations/catalog/reuse.py",
    "search/operations/catalog/access.py",
    "search/planning/index_filters.py",
    "search/planning/predicates.py",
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
