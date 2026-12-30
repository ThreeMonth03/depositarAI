"""Hold the cache lock and directory descriptors for one run."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from depositarai import private_io
from depositarai.operations.shared import paths
from depositarai.site import SiteError, catalog_source

from . import storage


@dataclass(frozen=True)
class CacheRun:
    root: Path
    root_fd: int
    folders: dict[str, int]
    run_id: str
    run_fd: int
    verify_lock: Callable[[], None]


def verify_directories(run: CacheRun):
    try:
        private_io.verify_directory(run.root_fd, run.root)
        for name, descriptor in run.folders.items():
            private_io.verify_directory(descriptor, run.root / name)
        private_io.verify_directory(run.run_fd, run.root / "runs" / run.run_id)
    except ValueError as error:
        raise storage.SyncError(
            "metadata cache directory changed during sync"
        ) from error


def _same_source(marker: dict[str, object]) -> bool:
    if marker == storage.MARKER:
        return True
    old, current = marker.copy(), storage.MARKER.copy()
    saved = old.pop("site", None)
    expected = current.pop("site", None)
    if old != current:
        return False
    if "site" in marker and (not isinstance(saved, dict) or "title" in saved):
        return False
    try:
        return catalog_source(saved) == catalog_source(expected)
    except SiteError:
        return False


def _admit_cache_layout(root_fd: int, folders: dict[str, int]):
    """Admit cache contents; retain each opened FD in the caller-owned map."""
    try:
        marker = storage.read_record(root_fd, "cache.json")
    except FileNotFoundError:
        if set(os.listdir(root_fd)) != {".sync.lock"}:
            raise storage.SyncError(
                "unmarked cache is not empty; inspect it before reuse"
            ) from None
        for name in ("snapshots", "bundles", "runs"):
            folders[name] = storage.private_directory(
                root_fd, name, create=True
            )
        storage.write_record(root_fd, "cache.json", storage.MARKER)
    else:
        if (
            type(marker) is not dict
            or type(marker.get("schema_version")) is not int
            or not _same_source(marker)
        ):
            raise storage.SyncError("invalid public metadata cache marker")
        for name in ("snapshots", "bundles", "runs"):
            folders[name] = storage.private_directory(root_fd, name)
        if marker != storage.MARKER:
            storage.write_record(
                root_fd, "cache.json", storage.MARKER, replace=True
            )


@contextmanager
def locked_cache(root: str | Path):
    """Hold the metadata sync lock with the verified cache layout open."""
    root = storage.real_path(root)
    if root in (Path("/"), Path.home(), paths.repository_root()):
        raise storage.SyncError("use a dedicated private cache directory")
    with (
        private_io.opened_directory(root) as root_fd,
        private_io.lock_file(
            root_fd,
            ".sync.lock",
            busy=storage.SyncError("another metadata sync is running"),
            unsafe=storage.SyncError("unsafe metadata sync lock"),
            changed=storage.SyncError(
                "metadata sync lock changed while being opened"
            ),
        ) as verify_lock,
    ):
        folders: dict[str, int] = {}
        try:
            _admit_cache_layout(root_fd, folders)
            yield root, root_fd, folders, verify_lock
        finally:
            for fd in folders.values():
                os.close(fd)


@contextmanager
def open_run(cache_root: Path) -> Iterator[CacheRun]:
    """Keep the run open through publication or quarantine."""
    with locked_cache(cache_root) as (root, root_fd, folders, verify_lock):
        storage.delete_old_runs(root_fd, folders["runs"])
        run_id = uuid.uuid4().hex
        run_fd = storage.private_directory(
            folders["runs"], run_id, create=True
        )
        try:
            yield CacheRun(root, root_fd, folders, run_id, run_fd, verify_lock)
        finally:
            os.close(run_fd)
