"""Private metadata record IO shared by sync and catalog preparation.

The source adapter owns the bounded JSON policy. Private IO owns descriptor,
identity and durable-publication checks; this layer preserves cache
diagnostics. It does not download metadata, lock caches or authorize catalog
promotion.
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import os
import re
import shutil
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.build import builder
from depositarai.catalog.build.codec import strict_json
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.codec import EmbeddingIdentity
from depositarai.catalog.layout import MANIFEST_NAME, MAX_MANIFEST_BYTES
from depositarai.site import BUILT_IN, SITE

from .ckan import ENDPOINT

_LOGGER = logging.getLogger(__name__)
MAX_RECORD_BYTES = 4 * 1024**2
RUN_ID = re.compile(r"[0-9a-f]{32}")
# Two weeks of nightly receipts.
KEPT_RUNS = 14
# Keep the full settings on disk for the previous version of the refresh.
_OWN = (
    {} if SITE.settings() == BUILT_IN.settings() else {"site": SITE.settings()}
)
MARKER = {
    "schema_version": 1,
    "kind": "depositar-public-metadata-cache",
    "endpoint": ENDPOINT,
    **_OWN,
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

    def build(self, snapshot: Path, **context: Any):
        if self.recipe_version is not None:
            context["recipe_version"] = self.recipe_version
        if self.embedding_identity is not None:
            context["embedding_identity"] = self.embedding_identity
        return builder.build_bundle(
            snapshot, self.cache_root / "bundles", **context
        )


def real_path(path: str | Path):
    """Require an absolute real path without symlink components."""
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise SyncError("use an absolute real path without symlink components")
    return path


@dataclass(frozen=True)
class Baseline:
    """Bind one fully verified catalog to its sealed location for one sync."""

    path: Path
    manifest_sha256: str
    catalog: CatalogBundle = field(init=False)

    def __post_init__(self):
        catalog = CatalogBundle.load(
            real_path(self.path),
            expected_manifest_sha256=self.manifest_sha256,
            retain_display=True,
        )
        object.__setattr__(self, "catalog", catalog)


def file_bytes(parent_fd: int, name: str, *, mode: int, limit: int):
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
    bundle_fd: int,
    path: str | Path,
    expected: str,
    changed: Exception,
    unsafe: type[ValueError] = SyncError,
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
    return strict_json(raw)


def bundle_manifest(
    path: str | Path,
    expected: str,
    changed: Exception,
    unsafe: type[ValueError] = SyncError,
):
    """Open a bundle only to read its manifest."""
    with private_io.opened_directory(path, mode=0o500) as bundle_fd:
        return read_manifest(bundle_fd, path, expected, changed, unsafe)


def bundle_source_sha256(path: str | Path, expected: str, changed: Exception):
    manifest = bundle_manifest(path, expected, changed, ValueError)
    return manifest["artifacts"]["source.jsonl.gz"]["sha256"]


def cached_source_matches(
    bundle_path: Path,
    catalog: CatalogBundle,
    raw: bytes,
    latest: Mapping[str, Any],
):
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


def _snapshot_records_sha256(raw: bytes, expanded_bytes: int):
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


def read_record(parent_fd: int, name: str):
    """Read a mode-0600 record with the bounded metadata-source JSON policy."""
    return strict_json(
        file_bytes(parent_fd, name, mode=0o600, limit=MAX_RECORD_BYTES)
    )


def write_record(
    parent_fd: int,
    name: str,
    value: Mapping[str, Any],
    *,
    replace: bool = False,
):
    """Publish a private cache record, replacing it only when explicitly
    allowed.
    """
    try:
        private_io.write_json(
            parent_fd, name, value, replace=replace, max_bytes=MAX_RECORD_BYTES
        )
    except ValueError as error:
        raise SyncError("cache record publication invariant failed") from error


def private_directory(parent_fd: int, name: str, *, create: bool = False):
    """Open an operator-owned mode-0700 child through a retained parent FD."""
    try:
        return private_io.open_child_directory(parent_fd, name, create=create)
    except ValueError as error:
        raise SyncError(
            "cache directory must remain operator-owned mode 0700"
        ) from error


def _old_runs(root_fd: int, runs_fd: int):
    """All but the latest runs, without those whose receipt a later sync
    reads.
    """
    in_use = set()
    if "latest.json" in os.listdir(root_fd):
        latest = read_record(root_fd, "latest.json")
        in_use.add(latest["run_id"])
        # A damaged pointer must not authorize deletion of its evidence.
        if latest["schema_version"] != 1 or "source_observation" in latest:
            in_use.add(latest["source_observation"]["evidence_run_id"])
        if any(not RUN_ID.fullmatch(name) for name in in_use):
            raise SyncError("invalid latest metadata cache pointer")
    with os.scandir(runs_fd) as entries:
        runs = [
            (entry.stat(follow_symlinks=False).st_mtime_ns, entry.name)
            for entry in entries
            if RUN_ID.fullmatch(entry.name)
        ]
    older = sorted(runs, reverse=True)[KEPT_RUNS - 1 :]
    return [name for _, name in older if name not in in_use]


def delete_old_runs(root_fd: int, runs_fd: int):
    """Leave room for a new run among the latest ones. The sync goes on
    without a deletion that fails.
    """
    try:
        names = _old_runs(root_fd, runs_fd)
    except (
        OSError,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as error:
        _LOGGER.warning("metadata_runs_kept error=%s", type(error).__name__)
        return
    for name in names:
        try:
            shutil.rmtree(name, dir_fd=runs_fd)
        except OSError as error:
            _LOGGER.warning(
                "metadata_run_kept run=%s error=%s", name, type(error).__name__
            )
