"""Stage one immutable catalog and publish its receipt before latest.json."""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from depositarai.catalog.bundle import CatalogBundle

from . import cache, evidence, failures, options, profiles, scan_pair, storage
from .ckan import ENDPOINT
from .comparison import compare
from .download import (
    DOWNLOAD_BUDGET_SECONDS,
    LOCAL_BUILD_BUDGET_SECONDS,
    RETRY_DOWNLOAD_BUDGET_SECONDS,
    Download,
)
from .scan import PageFetch
from .snapshot import Candidate, select_candidate, verify_binding


def _baseline(value: storage.Baseline | tuple[str | Path, str] | None):
    if value is None or isinstance(value, storage.Baseline):
        return value
    if not isinstance(value, tuple) or len(value) != 2:
        raise storage.SyncError(
            "baseline must be (bundle_path, manifest_sha256)"
        )
    path, manifest = value
    return storage.Baseline(Path(path), manifest)


def _ready_report(
    run: cache.CacheRun,
    before: CatalogBundle | None,
    candidate: Candidate,
    decision_at: float,
    download: Download,
    started: float,
    profile_report: Mapping[str, Any],
):
    built, catalog, latest = (
        candidate.built,
        candidate.catalog,
        candidate.latest,
    )
    return {
        "schema_version": 2,
        "status": "ready",
        "run_id": run.run_id,
        "snapshot_path": str(candidate.snapshot_path),
        "snapshot_sha256": latest["snapshot_sha256"],
        "bundle_path": built["bundle_path"],
        "bundle_id": catalog.bundle_id,
        "manifest_sha256": catalog.manifest_sha256,
        "document_count": len(catalog.documents),
        "publisher_spellings": {
            "with_second_spelling": catalog.publishers.with_second_spelling,
            "collisions": catalog.publishers.collisions,
        },
        "cache_hit": candidate.cache_used_at is not None,
        "bundle_created": built["created"],
        "unchanged": before is not None
        and before.bundle_id == catalog.bundle_id
        and before.manifest_sha256 == catalog.manifest_sha256,
        "source_endpoint": ENDPOINT,
        "source_consistency": latest["source_consistency"],
        "fetched_at": latest["fetched_at"],
        "source_observation": latest["source_observation"],
        "decision_at": decision_at,
        "cache_used_at": candidate.cache_used_at,
        **download.receipt_fields(),
        "geometry_budget": built["geometry_budget"],
        "diff": compare(before, catalog),
        "elapsed_seconds": time.monotonic() - started,
        "receipt_path": str(run.root / "runs" / run.run_id / "result.json"),
        "promotion_allowed": False,
        "live_index_modified": False,
        "models_called": False,
        "resource_profiles": profile_report,
    }


def _receipt(report: dict[str, Any]):
    """Keep preview counts in the operator's report only."""
    profiles = report["resource_profiles"]
    rows = [
        {key: value for key, value in row.items() if key != "omitted_columns"}
        for row in profiles["resources"]
    ]
    return {**report, "resource_profiles": {**profiles, "resources": rows}}


def sync(
    cache_root: str | Path | storage.CatalogTarget,
    *,
    baseline: storage.Baseline | tuple[str | Path, str] | None = None,
    snapshot: str | Path | None = None,
    fetch: PageFetch | None = None,
    selection: profiles.ProfileSelection | None = None,
    settings: options.SyncPolicy | None = None,
    field_losses: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    """Stage an immutable snapshot, bundle, and change report.

    Pass a baseline as (path, manifest_sha256) or a verified Baseline.
    A snapshot bypasses the download and TTL. Only verified scans may
    supply online metadata. File reading uses the remaining download time.
    If requested, collect lost field names by ID for the installer only.
    """
    if selection is None:
        selection = profiles.ProfileSelection()
    if settings is None:
        settings = options.SyncPolicy()
    options.check_ttl(settings.ttl_seconds)
    if type(settings.force) is not bool:
        raise storage.SyncError("force is outside its bounded policy")
    profiles.check_profile_selection(selection, baseline)
    if snapshot is not None and fetch is not None:
        raise storage.SyncError(
            "offline snapshot and network fetch are mutually exclusive"
        )
    # Refuse bad active identity before any network request.
    baseline = _baseline(baseline)
    before = baseline.catalog if baseline else None
    started = time.monotonic()
    download_deadline = started + (
        RETRY_DOWNLOAD_BUDGET_SECONDS
        if settings.retry_source
        else DOWNLOAD_BUDGET_SECONDS
    )
    deadline = download_deadline + LOCAL_BUILD_BUDGET_SECONDS
    if settings.outer_deadline is not None:
        deadline = min(deadline, settings.outer_deadline)
    download = Download(
        min(download_deadline, deadline), retry=settings.retry_source
    )
    if not isinstance(cache_root, storage.CatalogTarget):
        cache_root = storage.CatalogTarget(Path(cache_root))

    with cache.open_run(cache_root.cache_root) as run:
        try:
            storage.write_record(
                run.run_fd,
                "started.json",
                {"schema_version": 2, "run_id": run.run_id},
            )
            candidate = select_candidate(
                run, cache_root, download, snapshot, fetch, settings, deadline
            )
            profile_report = profiles.apply_profiles(
                cache_root,
                candidate,
                selection,
                baseline if selection.carry_profiles else None,
                deadline,
            )
            latest = candidate.latest
            latest.update(
                run_id=run.run_id,
                bundle_id=candidate.catalog.bundle_id,
                manifest_sha256=candidate.catalog.manifest_sha256,
            )
            decision_at = scan_pair.operator_time()
            evidence.validate_observation(
                latest["source_observation"], latest, decision_at
            )
            evidence.check_deadline(deadline)
            cache.verify_directories(run)
            report = _ready_report(
                run,
                before,
                candidate,
                decision_at,
                download,
                started,
                profile_report,
            )
            evidence.receipt_times(report, latest, decision_at)
            verify_binding(
                run,
                candidate.snapshot_path,
                Path(report["bundle_path"]),
                candidate.catalog,
                latest,
            )
            evidence.check_deadline(deadline)
            cache.verify_directories(run)
            run.verify_lock()
            storage.write_record(run.run_fd, "result.json", _receipt(report))
            storage.write_record(
                run.root_fd, "latest.json", latest, replace=True
            )
        except Exception as error:
            failures.record_failure(run.run_fd, error, download)
            raise
        if field_losses is not None:
            field_losses.update(download.reconciliation.losses)
        return report
