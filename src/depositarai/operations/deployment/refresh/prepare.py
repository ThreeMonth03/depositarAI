"""Verify the incumbent, compare the source and prepare a changed catalog."""

import shutil
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.catalog import (
    chunks,
    reuse,
)
from depositarai.operations.catalog.transport import (
    OpenSearchClient,
    TransportError,
)
from depositarai.operations.deployment.release import capacity
from depositarai.operations.metadata_sync import (
    options,
    profiles,
    scan_pair,
    sync,
)
from depositarai.operations.metadata_sync.storage import (
    CatalogTarget,
)
from depositarai.operations.shared import source_identity

from . import difference, preflight, reader, retirement
from . import status as refresh_status
from .candidate import build_candidate, candidate_release
from .cluster import (
    Cluster,
    check,
    remaining,
)
from .preflight import catalog_index_name
from .record import (
    COMPARED,
    NAMESPACE,
    RefreshStateError,
    api_name,
    rejected,
)
from .recovery import retired_slot
from .timing import RefreshDeferredError, RefreshWindow


def prepare(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    schedule: RefreshWindow,
    progress: refresh_status.Progress,
):
    try:
        progress.stage = "certificates"
        client, tls_report = preflight.check_refresh_tls(cluster, cfg)
        result = prepare_catalog(
            cluster, cfg, state, save, schedule, progress, client
        )
    except capacity.SchedulerCapacityError:
        raise
    except Exception as error:
        if time.monotonic() >= cluster.deadline:
            raise RefreshDeferredError("prepare_deadline") from error
        raise
    if (
        time.monotonic() >= cluster.deadline
        or datetime.now(timezone.utc) >= schedule.prepare_end
    ):
        raise RefreshDeferredError("prepare_deadline")
    if tls_report["findings"]:
        result["certificates"] = tls_report["findings"]
    return result


def disk_space(
    root: Path, active: Mapping[str, Any], client: OpenSearchClient
):
    index = catalog_index_name(active)
    try:
        status, data = client.request("GET", f"/{index}/_stats/store")
        if status != 200 or data is None:
            raise ValueError
        check(data["_shards"]["failed"] == 0)
        store = data["indices"][index]["primaries"]["store"]["size_in_bytes"]
        check(type(store) is int and store > 0)
    except (OSError, ValueError, KeyError, TypeError):
        return {"space_error": "index_size"}
    try:
        bundle = Path(active["bundle_path"])
        size = sum(file.stat().st_size for file in bundle.iterdir())
        check(size > 0)
        missing = 2 * (size + store) - shutil.disk_usage(root).free
    except (OSError, ValueError, KeyError, TypeError):
        return {"space_error": "disk_usage"}
    if missing > 0:
        return {"missing_bytes": missing}
    return None


def _inventory_matches(
    client: OpenSearchClient, bundle: CatalogBundle, index: str
):
    try:
        reuse.verify_stored_inventory(client, bundle, index)
    except TransportError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
    return True


def _embedding_image(cluster: Cluster):
    """Return the digest of the image that would make the new vectors."""
    deployment = cluster.get("deployment", "filtered-embedding")
    [server] = deployment["spec"]["template"]["spec"]["containers"]
    return server["image"].rpartition("@")[2]


def prepare_catalog(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    schedule: RefreshWindow,
    progress: refresh_status.Progress,
    client: OpenSearchClient,
):
    progress.stage = "verify_active"
    active = state["active"]
    revision = source_identity.require_clean_revision(Path.cwd())
    if active["revision"] != revision:
        raise RefreshStateError("k3s_refresh_revision_mismatch")
    cluster.verify_route(active, state["service_uid"])
    baseline = preflight.load_catalog(active)
    bundle = baseline.catalog
    current = chunks.embedding_identity(cfg["embedding"])
    # A release can end before it has checked its new embedding image.
    accepted = (Path(cfg["root"]) / COMPARED).read_text().strip()
    if (
        not chunks.matches_build(bundle.embedding_identity, current)
        or _embedding_image(cluster) != accepted
    ):
        return {
            "status": "paused",
            "reason": "catalog_embedding_identity_changed",
        }
    if pause := retirement.review(cfg, state, bundle.recipe_version):
        return pause
    progress.stage = "disk_space"
    if problem := disk_space(Path(cfg["root"]), active, client):
        return {
            "status": "failed",
            "reason": "refresh_space",
            **problem,
        }
    progress.stage = "scheduler_capacity"
    generation = uuid4().hex[:16]
    spec, headroom = capacity.refresh_capacity(
        cluster,
        NAMESPACE,
        api_name(active["slot"]),
        api_name(generation),
        retired_slot(cfg, state),
    )
    state["day"] = schedule.prepare_end.date().isoformat()
    save()
    cache = Path(cfg["root"]) / "cache"
    progress.stage = "sync_source"
    reconciliation = scan_pair.Reconciliation()
    with reader.reading(cluster, cfg, active) as read_files:
        report = sync.sync(
            CatalogTarget(cache, RECIPE_VERSION, current),
            baseline=baseline,
            selection=profiles.ProfileSelection(
                carry_profiles=True, read_files=read_files
            ),
            settings=options.SyncPolicy(
                force=True, retry_source=True, outer_deadline=cluster.deadline
            ),
            reconciliation=reconciliation,
        )
    progress.files = report["resource_profiles"].get("files")
    progress.lost_entries = report["diff"].get("lost_entries")
    checks = report["source_count_checks"]
    [*_, last] = checks
    progress.oversized_record_ids = last.get("oversized_record_ids")
    progress.refused_record_ids = last.get("refused_record_ids")
    remaining(cluster.deadline, 1)
    result = difference.review(
        cluster,
        cfg,
        spec,
        report["diff"],
        bundle,
        skipped=reconciliation.skipped,
    )
    if rejected(state, report.get("bundle_id", active["bundle_id"])):
        return {"status": "paused", "reason": "catalog_rejected"}
    if result["status"] == "unchanged":
        progress.stage = "verify_inventory"
        if not _inventory_matches(client, bundle, catalog_index_name(active)):
            return {"status": "failed", "reason": "refresh_index_mismatch"}
        return {**result, "fetched_at": report["fetched_at"]}
    if result["status"] != "changed":
        return result
    progress.stage = "scheduler_capacity"
    progress.capacity = capacity.capacity_counts(headroom)
    if headroom["reasons"]:
        raise RefreshDeferredError("scheduler_capacity")
    progress.stage = "prepare_candidate"
    candidate = candidate_release(cache, report, revision, generation)
    build_candidate(cluster, cfg, state, save, candidate, progress, spec)
    return {
        "diff": result["diff"],
        "bundle_id": candidate["bundle_id"],
        "reused_documents": candidate["reused_documents"],
        "over_reuse_limit": candidate["over_reuse_limit"],
    }
