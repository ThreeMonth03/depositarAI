"""Select a verified cached snapshot or seal a new metadata baseline."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from depositarai.catalog import metadata
from depositarai.catalog.build import policy
from depositarai.catalog.build import snapshot as snapshots
from depositarai.catalog.build import storage as build_storage
from depositarai.catalog.bundle import CatalogBundle
from depositarai.serialization import compact_json

from . import evidence, scan_pair, storage
from .cache import CacheRun, verify_directories
from .ckan import ENDPOINT
from .download import Download
from .options import SyncPolicy
from .scan import PageFetch

_INCOMING = "snapshot.jsonl.gz"


@dataclass
class Candidate:
    snapshot_path: Path
    latest: dict[str, Any]
    built: dict[str, Any]
    catalog: CatalogBundle
    cache_used_at: float | None = None


def _retained_bytes(run: CacheRun, name: str, digest: str):
    raw = storage.file_bytes(
        run.folders["snapshots"],
        name,
        mode=0o400,
        limit=policy.MAX_COMPRESSED_BYTES,
    )
    if hashlib.sha256(raw).hexdigest() != digest:
        raise storage.SyncError("cached metadata snapshot digest mismatch")
    return raw


def verify_binding(
    run: CacheRun,
    snapshot: Path,
    bundle_path: Path,
    catalog: CatalogBundle,
    latest: Mapping[str, Any],
):
    """Check the retained bytes against the catalog used by the receipt."""
    raw = _retained_bytes(run, snapshot.name, latest["snapshot_sha256"])
    matches = storage.cached_source_matches(bundle_path, catalog, raw, latest)
    if not matches or len(catalog.documents) != latest["document_count"]:
        raise storage.SyncError(
            "cached snapshot and sealed bundle identities disagree"
        )


def _cached_snapshot(run: CacheRun, ttl_seconds: float):
    """Check the retained files even when the TTL has expired."""
    checked_at = scan_pair.operator_time()
    try:
        value = evidence.verified_latest(run, checked_at)
        root = run.root
        snapshot = (
            root
            / "snapshots"
            / ("sha256-" + value["snapshot_sha256"] + ".jsonl.gz")
        )
        bundle_path = root / "bundles" / ("sha256-" + value["bundle_id"])
        catalog = CatalogBundle.load(
            bundle_path, expected_manifest_sha256=value["manifest_sha256"]
        )
        verify_binding(run, snapshot, bundle_path, catalog, value)
    except FileNotFoundError:
        if "latest.json" in os.listdir(run.root_fd):
            raise storage.SyncError(
                "latest metadata cache is incomplete"
            ) from None
        return None
    if checked_at - value["fetched_at"] <= ttl_seconds:
        return snapshot, value
    return None


def _retain_snapshot(run: CacheRun):
    root, snapshots_fd, run_fd = run.root, run.folders["snapshots"], run.run_fd
    raw = storage.file_bytes(
        run_fd,
        _INCOMING,
        mode=0o400,
        limit=policy.MAX_COMPRESSED_BYTES,
    )
    snapshot_sha = hashlib.sha256(raw).hexdigest()
    snapshot_path = (
        root / "snapshots" / ("sha256-" + snapshot_sha + ".jsonl.gz")
    )
    try:
        build_storage.rename_noreplace(
            run_fd, _INCOMING, snapshots_fd, snapshot_path.name
        )
    except FileExistsError:
        _retained_bytes(run, snapshot_path.name, snapshot_sha)
        os.unlink(_INCOMING, dir_fd=run_fd)
    os.fsync(snapshots_fd)
    os.fsync(run_fd)
    return snapshot_path, snapshot_sha


def _write_snapshot(run: CacheRun, records: Sequence[Mapping[str, Any]]):
    ordered = sorted(
        ((metadata.package_identity(item, {})[0], item) for item in records),
        key=lambda pair: pair[0],
    )
    if len({identifier for identifier, _ in ordered}) != len(ordered):
        raise storage.SyncError(
            "metadata snapshot contains duplicate dataset IDs"
        )
    rows = [item for _, item in ordered]
    if any(
        len(compact_json(item) + b"\n") > policy.MAX_LINE_BYTES
        for item in rows
    ):
        raise storage.SyncError("metadata snapshot exceeds its line limit")
    build_storage.write_gzip_jsonl(run.run_fd, _INCOMING, rows)


def _build_baseline(target: storage.CatalogTarget, path: Path):
    built = target.build(path)
    catalog = CatalogBundle.load(
        Path(built["bundle_path"]),
        expected_manifest_sha256=built["manifest_sha256"],
        retain_display=True,
    )
    return built, catalog


def select_candidate(
    run: CacheRun,
    target: storage.CatalogTarget,
    download: Download,
    snapshot: str | Path | None,
    fetch: PageFetch | None,
    settings: SyncPolicy,
    deadline: float,
):
    if snapshot is None and settings.ttl_seconds > 0 and not settings.force:
        cached = _cached_snapshot(run, settings.ttl_seconds)
        if cached is not None:
            path, latest = cached
            used_at = scan_pair.operator_time()
            # Start from metadata even if the cached bundle has file texts.
            built, catalog = _build_baseline(target, path)
            return Candidate(path, latest, built, catalog, used_at)

    records: Sequence[Mapping[str, Any]]
    interval: tuple[float | None, float | None]
    if snapshot is None:
        records, interval = download.acquire(fetch)
    else:
        records = snapshots.load_source(str(storage.real_path(snapshot)))
        records = [metadata.public_package(item) for item in records]
        interval = (None, None)
    evidence.check_deadline(deadline)
    verify_directories(run)
    reconciled = download.reconciliation.confirmed
    if reconciled:
        storage.write_record(
            run.run_fd, "reconciliation.json", {"ids": reconciled}
        )

    _write_snapshot(run, records)
    incoming = run.root / "runs" / run.run_id / _INCOMING
    built, catalog = _build_baseline(target, incoming)
    snapshot_path, snapshot_sha = _retain_snapshot(run)
    latest = {
        "schema_version": 2,
        "endpoint": ENDPOINT,
        "run_id": run.run_id,
        "snapshot_sha256": snapshot_sha,
        "bundle_id": catalog.bundle_id,
        "manifest_sha256": catalog.manifest_sha256,
        "fetched_at": scan_pair.operator_time(),
        "source_consistency": (
            "offline_not_checked"
            if snapshot is not None
            else "two_reconciled_full_scans"
            if reconciled
            else "two_matching_full_scans"
        ),
        "document_count": len(catalog.documents),
        "source_observation": evidence.observation(
            "complete_online" if snapshot is None else "unknown_offline",
            snapshot_sha,
            run.run_id,
            interval,
        ),
    }
    evidence.validate_observation(
        latest["source_observation"], latest, latest["fetched_at"]
    )
    return Candidate(snapshot_path, latest, built, catalog)
