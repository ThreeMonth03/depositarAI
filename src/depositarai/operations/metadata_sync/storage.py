"""Private metadata record IO shared by sync and catalog preparation.

The source adapter owns the bounded JSON policy. Private IO owns descriptor,
identity and durable-publication checks; this layer preserves cache
diagnostics. It does not download metadata, lock caches or authorize catalog
promotion.
"""

import gzip
import hashlib
import os
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from depositarai import private_io
from depositarai.catalog.build import builder
from depositarai.catalog.bundle import MANIFEST_NAME, MAX_MANIFEST_BYTES
from depositarai.catalog.codec import EmbeddingIdentity
from depositarai.operations.metadata_sync import source
from depositarai.site import BUILT_IN, SITE

MAX_RECORD_BYTES = 4 * 1024**2
# A cache with another marker belongs to another site or another site file.
MARKER = {
    "schema_version": 1,
    "kind": "depositar-public-metadata-cache",
    "endpoint": source.ENDPOINT,
    **({} if SITE == BUILT_IN else {"site": vars(SITE)}),
}


class SyncError(ValueError):
    """A cache boundary failed; callers must not promote any intermediate
    data.
    """


@dataclass(frozen=True)
class CatalogTarget:
    """Select the cache and producer identity for metadata sync."""

    cache_root: Path
    recipe_version: int | None = None
    embedding_identity: EmbeddingIdentity | None = None

    def build(self, snapshot, **context):
        if self.recipe_version is not None:
            context["recipe_version"] = self.recipe_version
        if self.embedding_identity is not None:
            context["embedding_identity"] = self.embedding_identity
        return builder.build_bundle(
            snapshot, self.cache_root / "bundles", **context
        )


def real_path(path):
    """Require an absolute real path without symlink components."""
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise SyncError("use an absolute real path without symlink components")
    return path


def file_bytes(parent_fd, name, *, mode, limit):
    """Read a bounded private file using the cache's diagnostic contract."""
    try:
        return private_io.read_file(
            parent_fd, name, mode=mode, max_bytes=limit
        )
    except ValueError as error:
        raise SyncError(
            "cache file ownership, mode, links or size are unsafe"
        ) from error


def read_manifest(
    bundle_fd, path, expected, changed, unsafe: type[ValueError] = SyncError
):
    """Read the manifest of an open bundle, or raise `changed` if it doesn't
    have the expected digest. `unsafe` is the error type for its file.
    """
    try:
        raw = private_io.read_file(
            bundle_fd, MANIFEST_NAME, mode=0o400, max_bytes=MAX_MANIFEST_BYTES
        )
    except ValueError as error:
        raise unsafe(*error.args) from error
    private_io.verify_directory(bundle_fd, path, mode=0o500)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise changed
    return source.strict_json(raw)


def bundle_manifest(
    path, expected, changed, unsafe: type[ValueError] = SyncError
):
    """Open a bundle only to read its manifest."""
    bundle_fd = private_io.open_directory(path, mode=0o500)
    try:
        return read_manifest(bundle_fd, path, expected, changed, unsafe)
    finally:
        os.close(bundle_fd)


def cached_source_matches(bundle_path, catalog, raw, latest):
    """Bind the retained snapshot to the verified bundle's source records."""
    changed = SyncError("cached bundle manifest changed after verification")
    manifest = bundle_manifest(bundle_path, latest["manifest_sha256"], changed)
    artifact = manifest["artifacts"]["source.jsonl.gz"]
    if artifact["sha256"] == latest["snapshot_sha256"]:
        return True
    return (
        _snapshot_records_sha256(raw, artifact["expanded_bytes"])
        == catalog.source_records_sha256
    )


def _snapshot_records_sha256(raw, expanded_bytes):
    digest = hashlib.sha256()
    try:
        with gzip.GzipFile(fileobj=BytesIO(raw), mode="rb") as stream:
            while chunk := stream.read(min(expanded_bytes + 1, 1024**2)):
                expanded_bytes -= len(chunk)
                if expanded_bytes < 0:
                    return None
                digest.update(chunk)
    except (OSError, EOFError, zlib.error):
        return None
    return digest.hexdigest() if expanded_bytes == 0 else None


def read_record(parent_fd, name):
    """Read a mode-0600 record with the bounded metadata-source JSON policy."""
    return source.strict_json(
        file_bytes(parent_fd, name, mode=0o600, limit=MAX_RECORD_BYTES)
    )


def write_record(parent_fd, name, value, *, replace=False):
    """Publish a private cache record, replacing it only when explicitly
    allowed.
    """
    try:
        private_io.write_json(
            parent_fd, name, value, replace=replace, max_bytes=MAX_RECORD_BYTES
        )
    except ValueError as error:
        raise SyncError("cache record publication invariant failed") from error


def private_directory(parent_fd, name, *, create=False):
    """Open an operator-owned mode-0700 child through a retained parent FD."""
    try:
        return private_io.open_child_directory(parent_fd, name, create=create)
    except ValueError as error:
        raise SyncError(
            "cache directory must remain operator-owned mode 0700"
        ) from error
