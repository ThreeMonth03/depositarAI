"""Load the catalog bundle for a k3s build and list the recipe inputs."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat

from search.catalog.build import storage as build_storage
from search.catalog.bundle import CatalogBundle
from search.operations.catalog import commands, policy
from search.operations.metadata import source as metadata_source, storage
from search.operations.shared import private_io, source_identity


MAX_SLOTS = 16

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
    "scripts/search_model_source.py",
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
    "search/operations/catalog/embedding_probe.py",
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
SECRET_NAMES = ("opensearch_admin_password",)
LEGACY_SECRET_NAMES = (
    *SECRET_NAMES,
    "fess_opensearch_password",
    "fess_app_cipher_key",
    "fess_initial_admin_password",
)
SECURITY_FILES = (
    "opensearch.yml",
    "root-ca.pem",
    "node.pem",
    "node-key.pem",
    "internal_users.yml",
    "roles.yml",
    "roles_mapping.yml",
)
MAX_SECURITY_BYTES = 64 * 1024


def _source_bytes(path):
    """Pin repository files before inspection; root-owned files are valid."""
    parent_fd = build_storage._open_directory_chain(
        str(path.parent), "repository source"
    )
    fd = None
    try:
        fd = os.open(
            path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=parent_fd,
        )
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid not in {0, os.geteuid()}
            or before.st_mode & 0o022
            or not 0 <= before.st_size <= commands.MAX_OUTPUT_BYTES
        ):
            raise commands.BackendError("unsafe repository source file")
        chunks, size = [], 0
        while True:
            chunk = os.read(
                fd, min(65536, commands.MAX_OUTPUT_BYTES + 1 - size)
            )
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > commands.MAX_OUTPUT_BYTES:
                raise commands.BackendError(
                    "repository source exceeds its byte limit"
                )
        after = os.fstat(fd)
        current = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
        if (
            size != before.st_size
            or not storage.same_file(before, after)
            or not storage.same_file(after, current)
        ):
            raise commands.BackendError(
                "repository source changed while being read"
            )
        return b"".join(chunks)
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent_fd)


def _write_file(path, content):
    storage.real_path(path)
    parent, missing = path.parent, []
    while not parent.exists():
        missing.append(parent.name)
        parent = parent.parent
    parent_fd = private_io.open_directory(parent)
    try:
        for name in reversed(missing):
            child = private_io.open_child_directory(
                parent_fd, name, create=True
            )
            os.close(parent_fd)
            parent_fd = child
        fd = os.open(
            path.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent_fd,
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)


def security_material_digest(data_root, *, legacy=False):
    """Seal actual small credential/config bytes, exposing one aggregate only.

    Bootstrap establishes certificate/hash validity. This read-only baseline
    detects valid-shaped secret replacement with an unchanged manifest. Model
    blobs and mutable index/dictionary files are deliberately excluded.
    """
    descriptors = []
    try:
        root_fd = private_io.open_directory(data_root)
        descriptors.append(root_fd)
        secret_fd = private_io.open_child_directory(root_fd, "secrets")
        descriptors.append(secret_fd)
        search_fd = private_io.open_child_directory(root_fd, "opensearch")
        descriptors.append(search_fd)
        config_fd = private_io.open_child_directory(search_fd, "config")
        descriptors.append(config_fd)
        names = LEGACY_SECRET_NAMES if legacy else SECRET_NAMES
        if set(os.listdir(secret_fd)) != set(names) or set(
            os.listdir(config_fd)
        ) != {*SECURITY_FILES, "security-material.sha256"}:
            raise commands.BackendError(
                "catalog security material inventory changed"
            )
        entries = [
            (secret_fd, "secrets/" + name, name, 0o600, 65) for name in names
        ]
        entries.extend(
            (
                config_fd,
                "opensearch/config/" + name,
                name,
                0o400,
                MAX_SECURITY_BYTES,
            )
            for name in SECURITY_FILES
        )
        entries.append(
            (
                config_fd,
                "opensearch/config/security-material.sha256",
                "security-material.sha256",
                0o600,
                MAX_SECURITY_BYTES,
            )
        )
        fingerprints = {}
        for fd, relative, name, mode, limit in entries:
            raw = private_io.read_file(fd, name, mode=mode, max_bytes=limit)
            fingerprints[relative] = hashlib.sha256(raw).hexdigest()
        for fd, relative, name, mode, limit in entries:
            raw = private_io.read_file(fd, name, mode=mode, max_bytes=limit)
            if hashlib.sha256(raw).hexdigest() != fingerprints[relative]:
                raise commands.BackendError(
                    "catalog security material changed while reading"
                )
        private_io.verify_directory(root_fd, data_root)
        private_io.verify_directory(secret_fd, data_root / "secrets")
        private_io.verify_directory(search_fd, data_root / "opensearch")
        private_io.verify_directory(config_fd, data_root / "opensearch/config")
        return hashlib.sha256(
            private_io.canonical({"schema_version": 1, "files": fingerprints})
        ).hexdigest()
    except (OSError, ValueError) as error:
        raise commands.BackendError(
            "catalog security material is unsafe or changed"
        ) from error
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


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


LEGACY_BUILD_FILES = (
    "deploy/docker/fess/Dockerfile",
    "deploy/docker/fess/Dockerfile.dockerignore",
    "deploy/docker/fess/entrypoint.sh",
    "deploy/docker/fess/fess_healthcheck.sh",
    "deploy/config/fess/scheduled_job.bulk",
)


def legacy_plan(plan):
    sources = plan.get("source_sha256", {})
    return type(sources) is dict and LEGACY_BUILD_FILES[0] in sources
