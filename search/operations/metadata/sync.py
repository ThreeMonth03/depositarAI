"""Stage public dataset metadata in a private cache.

The download reads pages of up to 100 datasets, one request at a time.
It waits at least 0.5 seconds after a page request ends before starting
the next, including across the two scans. Each request gets up to
30 seconds, limited by the remaining download time.

When retries are enabled, a retryable failure can restart both scans
up to twice. A mismatch waits 120–150 seconds before the first retry or
240–270 seconds before the second. Other retryable failures wait 0.5–1
second or 1–2 seconds. The download and all waits have up to 1150
seconds with retries enabled or 730 seconds without them. The overall
budget adds 95 seconds for local work. A caller's deadline can shorten
either budget.

Each online sync verifies two full scans, with direct checks for bounded
membership differences. An explicit TTL can reuse verified metadata.
An offline snapshot bypasses the download and TTL. Sync stages the result
for review.
"""

from __future__ import annotations

import fcntl
import hashlib
import math
import os
import random
import re
import stat
import time
import urllib.error
import uuid
from contextlib import contextmanager
from http.client import HTTPException, IncompleteRead
from pathlib import Path
from ssl import SSLCertVerificationError

from search.catalog import metadata, spatial
from search.catalog.build import policy
from search.catalog.build import snapshot as snapshots
from search.catalog.build import storage as build_storage
from search.catalog.bundle import (
    MAX_MANIFEST_BYTES,
    RESOURCE_CONTEXT_NAME,
    CatalogBundle,
)
from search.operations.metadata import source, storage
from search.operations.shared import private_io

MAX_RUNS = 128
CONSISTENCY_RETRY_DELAYS = ((120, 150), (240, 270))
MAX_RETRIES = len(CONSISTENCY_RETRY_DELAYS)
FULL_SCAN_PAIR_SECONDS = 192
# Keep the existing download and local-build allowances, with room for
# both waits when a scheduled scan pair disagrees.
DOWNLOAD_BUDGET_SECONDS = 730
RETRY_DOWNLOAD_BUDGET_SECONDS = DOWNLOAD_BUDGET_SECONDS + sum(
    upper for _, upper in CONSISTENCY_RETRY_DELAYS
)
LOCAL_BUILD_BUDGET_SECONDS = 95
CONSISTENCY_RETRY_CODES = frozenset(
    {"source_count_changed", "source_content_changed"}
)
RETRYABLE_CODES = CONSISTENCY_RETRY_CODES | frozenset(
    {
        "timeout",
        "source_page_missing",
        "source_http_5xx",
        "source_connection_failed",
    }
)
MAX_TTL_SECONDS = 7 * 86400
ONLINE_CONSISTENCY = frozenset(
    {"two_matching_full_scans", "two_reconciled_full_scans"}
)
ROOT = Path(__file__).resolve().parents[3]
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
MARKER = {
    "schema_version": 1,
    "kind": "depositar-public-metadata-cache",
    "endpoint": source.ENDPOINT,
}
FAILURE_DESCRIPTIONS = {
    "timeout": "Metadata download timed out or the sync budget expired.",
    "source_incomplete": "The source page was incomplete or oversized.",
    "source_page_missing": "An empty source page reported remaining datasets.",
    "source_count_changed": "The dataset count changed during download.",
    "source_content_changed": "Metadata differed between complete scans.",
    "source_http_5xx": "The metadata source returned a server error.",
    "source_connection_failed": "The metadata source connection failed.",
    "source_http_status": "The source returned an unexpected HTTP status.",
    "source_http_headers": "Source response headers failed validation.",
    "source_page_limit": "The source page failed its byte limit check.",
    "source_tls_certificate": "Source TLS certificate verification failed.",
    "source_json_invalid": "The source response failed strict JSON decoding.",
    "source_action_failed": "The source action did not report success.",
    "source_page_invalid": "The source result was not a page object.",
    "source_record_invalid": "A source record failed schema validation.",
    "source_id_order": "Source dataset IDs repeated or were out of order.",
    "source_snapshot_limit": "The source snapshot exceeded a dataset limit.",
    "source_invalid": "The source response failed validation.",
    "clock_invalid": "The operator clock returned an invalid timestamp.",
    "clock_reversed": "The operator clock moved backward during observation.",
    "clock_future": "Retained source evidence has a future timestamp.",
    "evidence_invalid": "Source observation evidence failed validation.",
    "io_failure": "Metadata sync could not complete an I/O operation.",
    "sync_invalid": "Metadata sync inputs or local records failed validation.",
    "unexpected_failure": "Metadata sync failed unexpectedly.",
}


class ObservationError(storage.SyncError):
    """Refuse invalid observation evidence before publishing latest."""

    def __init__(self, message, *, code="evidence_invalid"):
        super().__init__(message)
        self.code = code


def _verify_cache_directories(root, root_fd, folders, run_id, run_fd):
    try:
        private_io.verify_directory(root_fd, root)
        for name, descriptor in folders.items():
            private_io.verify_directory(descriptor, root / name)
        private_io.verify_directory(run_fd, root / "runs" / run_id)
    except ValueError as error:
        raise storage.SyncError(
            "metadata cache directory changed during sync"
        ) from error


def _admit_cache_layout(root_fd, folders):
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
        storage.write_record(root_fd, "cache.json", MARKER)
    else:
        if (
            type(marker) is not dict
            or marker != MARKER
            or type(marker.get("schema_version")) is not int
        ):
            raise storage.SyncError("invalid public metadata cache marker")
        for name in ("snapshots", "bundles", "runs"):
            folders[name] = storage.private_directory(root_fd, name)


@contextmanager
def locked_cache(root):
    """Hold the metadata sync lock with the verified cache layout open."""
    root = storage.real_path(root)
    if root in (Path("/"), Path.home(), ROOT):
        raise storage.SyncError("use a dedicated private cache directory")
    root_fd = private_io.open_directory(root)
    lock_fd = None
    folders = {}
    try:
        lock_fd = os.open(
            ".sync.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
            0o600,
            dir_fd=root_fd,
        )
        info = os.fstat(lock_fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise storage.SyncError("unsafe metadata sync lock")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise storage.SyncError(
                "another metadata sync is running"
            ) from None
        if not storage.same_file(
            info, os.stat(".sync.lock", dir_fd=root_fd, follow_symlinks=False)
        ):
            raise storage.SyncError(
                "metadata sync lock changed while being opened"
            )
        _admit_cache_layout(root_fd, folders)
        yield root, root_fd, folders
    finally:
        for fd in folders.values():
            os.close(fd)
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(root_fd)


def _open_run(runs_fd):
    if len(os.listdir(runs_fd)) >= MAX_RUNS:
        raise storage.SyncError(
            "metadata cache run limit reached; archive evidence first"
        )
    run_id = uuid.uuid4().hex
    return run_id, storage.private_directory(runs_fd, run_id, create=True)


def _baseline(value):
    if value is None:
        return None
    if not isinstance(value, tuple) or len(value) != 2:
        raise storage.SyncError(
            "baseline must be (bundle_path, manifest_sha256)"
        )
    path, manifest = value
    return CatalogBundle.load(
        storage.real_path(path), expected_manifest_sha256=manifest
    )


def _ring_key(ring):
    # The first vertex of a closed ring is arbitrary. Preserve its winding.
    vertices = tuple(ring[:-1])
    start = vertices.index(min(vertices))
    return vertices[start:] + vertices[:start]


def _shape_key(shape):
    kind = shape["type"]
    if kind == "GeometryCollection":
        value = tuple(_shape_key(child) for child in shape["geometries"])
    elif kind == "Polygon":
        value = tuple(_ring_key(ring) for ring in shape["coordinates"])
    elif kind == "MultiPolygon":
        value = tuple(
            tuple(_ring_key(ring) for ring in polygon)
            for polygon in shape["coordinates"]
        )
    else:
        value = shape["coordinates"]
    return kind, value


def _extent_key(extent):
    return {
        **extent,
        "shape": _shape_key(shape) if (shape := extent.get("shape")) else None,
    }


def _changed_fields(before, after, identifier, a, b):
    fields = {
        key
        for key in a.keys() | b.keys()
        if key not in {"depositar_bundle_id", "depositar_document_sha256"}
        and a.get(key) != b.get(key)
    }
    old, new = (
        bundle.condition_metadata[identifier] for bundle in (before, after)
    )
    fields.update(
        field
        for field in ("inferred_county", "inferred_language")
        if old.get(field) != new.get(field)
    )
    old_extent = old.get("extent", spatial.UNKNOWN)
    new_extent = new.get("extent", spatial.UNKNOWN)
    if old_extent != new_extent and _extent_key(old_extent) != _extent_key(
        new_extent
    ):
        fields.add("extent")
    return sorted(fields)


def compare(before, after):
    old = (
        {row["dataset_id"]: row for row in before.documents} if before else {}
    )
    new = {row["dataset_id"]: row for row in after.documents}
    added, missing = (
        sorted(new.keys() - old.keys()),
        sorted(old.keys() - new.keys()),
    )
    changed = []
    for identifier in sorted(old.keys() & new.keys()):
        a, b = old[identifier], new[identifier]
        fields = _changed_fields(before, after, identifier, a, b)
        if (
            fields
            or a["depositar_document_sha256"] != b["depositar_document_sha256"]
        ):
            changed.append(
                {
                    "dataset_id": identifier,
                    "fields": fields,
                    "before_sha256": a["depositar_document_sha256"],
                    "after_sha256": b["depositar_document_sha256"],
                }
            )
    reasons = []
    if missing:
        reasons.append(
            "missing_datasets_require_visibility_and_completeness_review"
        )
    if old and len(missing) * 10 >= len(old):
        reasons.append("at_least_ten_percent_of_baseline_missing")
    if old and len(new) > len(old) * 2:
        reasons.append("dataset_count_more_than_doubled")
    documents_changed = any((added, missing, changed))
    status = "no_search_change"
    if before is None:
        status = "initial_snapshot"
    elif documents_changed or before.recipe_version != after.recipe_version:
        status = "review_required"
    return {
        "status": status,
        "baseline_count": len(old),
        "candidate_count": len(new),
        "added": added,
        "missing": missing,
        "changed": changed,
        "unchanged_count": len(old.keys() & new.keys()) - len(changed),
        "review_reasons": reasons,
        "same_bundle": before is not None
        and before.bundle_id == after.bundle_id,
        "promotion_allowed": False,
    }


def _observation(kind, snapshot_sha256, run_id, interval=(None, None)):
    return {
        "schema_version": 1,
        "kind": kind,
        "clock": "operator_utc",
        "started_at": interval[0],
        "completed_at": interval[1],
        "source_endpoint": source.ENDPOINT,
        "snapshot_sha256": snapshot_sha256,
        "evidence_run_id": run_id,
    }


def _timestamp(value):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or value < 0
    ):
        raise ObservationError(
            "invalid metadata operator timestamp", code="clock_invalid"
        )
    return value


def _validate_observation(value, latest, checked_at):
    fields = set(_observation("unknown_legacy", "", ""))
    if (
        type(value) is not dict
        or set(value) != fields
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or type(value["kind"]) is not str
        or value["kind"]
        not in {"complete_online", "unknown_offline", "unknown_legacy"}
        or value["clock"] != "operator_utc"
        or value["source_endpoint"] != source.ENDPOINT
        or value["snapshot_sha256"] != latest["snapshot_sha256"]
        or type(value["evidence_run_id"]) is not str
        or re.fullmatch(r"[0-9a-f]{32}", value["evidence_run_id"]) is None
    ):
        raise ObservationError("invalid metadata source observation")
    fetched = _timestamp(latest["fetched_at"])
    if fetched > _timestamp(checked_at):
        raise ObservationError(
            "cached metadata timestamp is in the future", code="clock_future"
        )
    if value["kind"] == "complete_online":
        started, completed = (
            _timestamp(value["started_at"]),
            _timestamp(value["completed_at"]),
        )
        if started > completed:
            raise ObservationError(
                "metadata observation clock reversed", code="clock_reversed"
            )
        if completed > fetched:
            raise ObservationError(
                "metadata observation is in the future", code="clock_future"
            )
        consistent = latest["source_consistency"] in ONLINE_CONSISTENCY
    else:
        consistent = (
            value["started_at"] is None and value["completed_at"] is None
        )
        if value["kind"] == "unknown_offline":
            consistent = (
                consistent
                and latest["source_consistency"] == "offline_not_checked"
            )
    if not consistent:
        raise ObservationError("metadata observation consistency mismatch")


def _receipt_times(receipt, latest, checked_at):
    decision = _timestamp(receipt.get("decision_at"))
    if decision < latest["fetched_at"] or decision > checked_at:
        raise ObservationError(
            "metadata decision timestamp is in the future",
            code="clock_future",
        )
    used = receipt.get("cache_used_at")
    if (
        "cache_used_at" not in receipt
        or type(receipt.get("cache_hit")) is not bool
    ):
        raise ObservationError("invalid metadata cache-use evidence")
    if receipt["cache_hit"]:
        if not latest["fetched_at"] <= _timestamp(used) <= decision:
            raise ObservationError(
                "metadata cache-use clock reversed", code="clock_reversed"
            )
    elif used is not None:
        raise ObservationError("unexpected metadata cache-use timestamp")


def _source_receipt(receipt, latest, observation, run_id, version, checked_at):
    if (
        type(receipt) is not dict
        or type(receipt.get("schema_version")) is not int
        or receipt["schema_version"] != version
        or receipt.get("run_id") != run_id
        or receipt.get("status") != "ready"
        or receipt.get("source_endpoint") != source.ENDPOINT
        or any(
            receipt.get(key) != latest[key]
            for key in ("snapshot_sha256", "source_consistency", "fetched_at")
        )
    ):
        raise ObservationError("metadata source receipt identity mismatch")
    _timestamp(receipt["fetched_at"])
    if version == 1:
        if observation["kind"] != "unknown_legacy" or any(
            key in receipt
            for key in ("source_observation", "decision_at", "cache_used_at")
        ):
            raise ObservationError("invalid legacy metadata source receipt")
    else:
        original = receipt.get("source_observation")
        _validate_observation(original, latest, checked_at)
        if source.canonical(original) != source.canonical(observation):
            raise ObservationError("metadata source observation changed")
        _receipt_times(receipt, latest, checked_at)
        if receipt["cache_hit"] != (run_id != observation["evidence_run_id"]):
            raise ObservationError("metadata cache-use lineage mismatch")


def _read_receipt(folders, run_id):
    run_fd = storage.private_directory(folders["runs"], run_id)
    try:
        if "failure.json" in os.listdir(run_fd):
            raise storage.SyncError("latest metadata run is quarantined")
        return storage.read_record(run_fd, "result.json")
    finally:
        os.close(run_fd)


def _verified_latest(root, root_fd, folders, checked_at):
    value = storage.read_record(root_fd, "latest.json")
    fields = {
        "schema_version",
        "endpoint",
        "run_id",
        "snapshot_sha256",
        "bundle_id",
        "manifest_sha256",
        "fetched_at",
        "source_consistency",
        "document_count",
    }
    if type(value) is dict and value.get("schema_version") == 2:
        fields.add("source_observation")
    if (
        type(value) is not dict
        or set(value) != fields
        or type(value["schema_version"]) is not int
        or value["schema_version"] not in (1, 2)
        or value["endpoint"] != source.ENDPOINT
        or not isinstance(value["run_id"], str)
        or re.fullmatch(r"[0-9a-f]{32}", value["run_id"]) is None
        or any(
            not isinstance(value[key], str)
            or SHA256.fullmatch(value[key]) is None
            for key in ("snapshot_sha256", "bundle_id", "manifest_sha256")
        )
        or type(value["fetched_at"]) not in (int, float)
        or not math.isfinite(value["fetched_at"])
        or type(value["source_consistency"]) is not str
        or value["source_consistency"]
        not in ONLINE_CONSISTENCY | {"offline_not_checked"}
        or type(value["document_count"]) is not int
        or not 1 <= value["document_count"] <= policy.MAX_ROWS
    ):
        raise storage.SyncError("invalid latest metadata cache pointer")
    receipt = _read_receipt(folders, value["run_id"])
    for key in (
        "snapshot_sha256",
        "bundle_id",
        "manifest_sha256",
        "fetched_at",
        "source_consistency",
        "document_count",
    ):
        if type(receipt) is not dict or receipt.get(key) != value[key]:
            raise storage.SyncError(
                "latest pointer does not match its immutable receipt"
            )
    observation = (
        _observation(
            "unknown_legacy", value["snapshot_sha256"], value["run_id"]
        )
        if value["schema_version"] == 1
        else value["source_observation"]
    )
    _validate_observation(observation, value, checked_at)
    _source_receipt(
        receipt,
        value,
        observation,
        value["run_id"],
        value["schema_version"],
        checked_at,
    )
    origin_id = observation["evidence_run_id"]
    origin = (
        receipt
        if origin_id == value["run_id"]
        else _read_receipt(folders, origin_id)
    )
    _source_receipt(
        origin,
        value,
        observation,
        origin_id,
        1 if observation["kind"] == "unknown_legacy" else 2,
        checked_at,
    )
    snapshot = (
        root
        / "snapshots"
        / ("sha256-" + value["snapshot_sha256"] + ".jsonl.gz")
    )
    raw = storage.file_bytes(
        folders["snapshots"],
        snapshot.name,
        mode=0o400,
        limit=policy.MAX_COMPRESSED_BYTES,
    )
    if hashlib.sha256(raw).hexdigest() != value["snapshot_sha256"]:
        raise storage.SyncError("cached metadata snapshot digest mismatch")
    bundle_path = root / "bundles" / ("sha256-" + value["bundle_id"])
    catalog = CatalogBundle.load(
        bundle_path, expected_manifest_sha256=value["manifest_sha256"]
    )
    bundle_fd = private_io.open_directory(bundle_path, mode=0o500)
    try:
        manifest_raw = storage.file_bytes(
            bundle_fd,
            "bundle-manifest.json",
            mode=0o400,
            limit=MAX_MANIFEST_BYTES,
        )
    finally:
        os.close(bundle_fd)
    if hashlib.sha256(manifest_raw).hexdigest() != value["manifest_sha256"]:
        raise storage.SyncError(
            "cached bundle manifest changed after verification"
        )
    manifest = source.strict_json(manifest_raw)
    if (
        manifest["artifacts"]["source.jsonl.gz"]["sha256"]
        != value["snapshot_sha256"]
        or len(catalog.documents) != value["document_count"]
    ):
        raise storage.SyncError(
            "cached snapshot and sealed bundle identities disagree"
        )
    return (
        {
            **value,
            "schema_version": 2,
            "source_observation": observation,
        },
        snapshot,
        bundle_path,
        catalog,
    )


class MetadataDownloadError(source.MetadataSourceError):
    def __init__(self, code, download):
        super().__init__(
            "metadata download failed",
            code=code,
            count_checks=download.count_checks,
        )
        self.retry_count = len(download.retry_reasons)
        self._metadata_download = download


def _download_error_code(error):
    if isinstance(error, source.MetadataSourceError):
        return error.code
    if isinstance(error, urllib.error.HTTPError):
        error.close()
        if 500 <= error.code <= 599:
            return "source_http_5xx"
        return "source_http_status"
    if isinstance(error, urllib.error.URLError):
        error = error.reason
        if not isinstance(error, (TimeoutError, SSLCertVerificationError)):
            return "source_connection_failed"
    if isinstance(error, SSLCertVerificationError):
        return "source_tls_certificate"
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, (OSError, IncompleteRead)):
        return "source_connection_failed"
    return "source_invalid"


class _Download:
    """Acquire both scans from the beginning on each attempt."""

    def __init__(self, deadline, *, retry):
        self.deadline = deadline
        self.retry = retry
        self.retry_reasons = []
        self.count_checks = None
        self.reconciliation = source.Reconciliation()

    def acquire(self, fetch):
        while True:
            started = time.monotonic()
            try:
                records, interval, self.count_checks = (
                    source.observed_download(
                        self.deadline,
                        fetch,
                        reconciliation=self.reconciliation,
                    )
                )
                return records, interval
            except (ValueError, OSError, HTTPException) as error:
                checks = getattr(error, "count_checks", None)
                if checks is not None:
                    self.count_checks = checks
                if not self.retry:
                    raise
                elapsed = time.monotonic() - started
                code = _download_error_code(error)
                if not self._wait_to_retry(code):
                    raise MetadataDownloadError(code, self) from None
                self.retry_reasons.append(
                    {
                        "attempt": len(self.retry_reasons) + 1,
                        "error_code": code,
                        "elapsed_seconds": round(elapsed, 3),
                    }
                )

    def receipt_fields(self):
        fields = {
            "retry_count": len(self.retry_reasons),
            "retry_reasons": self.retry_reasons,
        }
        if self.count_checks is not None:
            fields["source_count_checks"] = self.count_checks
        return fields

    def _wait_to_retry(self, code):
        retries = len(self.retry_reasons)
        if (
            type(code) is not str
            or code not in RETRYABLE_CODES
            or retries >= MAX_RETRIES
        ):
            return False
        if code in CONSISTENCY_RETRY_CODES:
            delay = random.uniform(*CONSISTENCY_RETRY_DELAYS[retries])
            reserve = FULL_SCAN_PAIR_SECONDS
        else:
            maximum = 2**retries
            delay = random.uniform(maximum / 2, maximum)
            reserve = 0
        if time.monotonic() + delay + reserve >= self.deadline:
            return False
        time.sleep(delay)
        return time.monotonic() + reserve < self.deadline


def _check_deadline(deadline):
    if time.monotonic() >= deadline:
        raise ObservationError(
            "metadata sync deadline exceeded", code="timeout"
        )


def _cached_candidate(root, root_fd, folders, ttl_seconds):
    """Return a verified TTL decision, or no candidate without latest."""
    latest = None
    checked_at = source.operator_time()
    try:
        latest, snapshot_path, bundle_path, catalog = _verified_latest(
            root, root_fd, folders, checked_at
        )
    except FileNotFoundError:
        if "latest.json" in os.listdir(root_fd):
            raise storage.SyncError(
                "latest metadata cache is incomplete"
            ) from None
    if latest is not None:
        age = checked_at - latest["fetched_at"]
        return age <= ttl_seconds, latest, snapshot_path, bundle_path, catalog
    return None


def _retain_snapshot(root, snapshots_fd, run_fd):
    raw = storage.file_bytes(
        run_fd,
        "snapshot.jsonl.gz",
        mode=0o400,
        limit=policy.MAX_COMPRESSED_BYTES,
    )
    snapshot_sha = hashlib.sha256(raw).hexdigest()
    snapshot_path = (
        root / "snapshots" / ("sha256-" + snapshot_sha + ".jsonl.gz")
    )
    try:
        os.link(
            "snapshot.jsonl.gz",
            snapshot_path.name,
            src_dir_fd=run_fd,
            dst_dir_fd=snapshots_fd,
            follow_symlinks=False,
        )
    except FileExistsError:
        existing = storage.file_bytes(
            snapshots_fd,
            snapshot_path.name,
            mode=0o400,
            limit=policy.MAX_COMPRESSED_BYTES,
        )
        if hashlib.sha256(existing).hexdigest() != snapshot_sha:
            raise storage.SyncError(
                "existing immutable metadata snapshot is corrupted"
            ) from None
    os.unlink("snapshot.jsonl.gz", dir_fd=run_fd)
    os.fsync(run_fd)
    os.fsync(snapshots_fd)
    return snapshot_path, snapshot_sha


def _stage_snapshot(
    target, root_fd, folders, run_id, run_fd, download, snapshot, fetch, cutoff
):
    """Acquire and seal a snapshot and baseline without publishing latest."""
    root = target.cache_root
    if snapshot is None:
        records, interval = download.acquire(fetch)
    else:
        records = snapshots.load_source(str(storage.real_path(snapshot)))
        interval = (None, None)
    _check_deadline(cutoff)
    _verify_cache_directories(root, root_fd, folders, run_id, run_fd)
    reconciled = download.reconciliation.confirmed
    if reconciled:
        storage.write_record(
            run_fd, "reconciliation.json", {"ids": reconciled}
        )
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
        len(source.canonical(item) + b"\n") > policy.MAX_LINE_BYTES
        for item in rows
    ):
        raise storage.SyncError("metadata snapshot exceeds its line limit")
    build_storage.write_gzip_jsonl(run_fd, "snapshot.jsonl.gz", rows)
    incoming = root / "runs" / run_id / "snapshot.jsonl.gz"
    built = target.build(incoming)
    bundle_path = Path(built["bundle_path"])
    catalog = CatalogBundle.load(
        bundle_path,
        expected_manifest_sha256=built["manifest_sha256"],
    )
    snapshot_path, snapshot_sha = _retain_snapshot(
        root, folders["snapshots"], run_fd
    )
    latest = {
        "schema_version": 2,
        "endpoint": source.ENDPOINT,
        "run_id": run_id,
        "snapshot_sha256": snapshot_sha,
        "bundle_id": catalog.bundle_id,
        "manifest_sha256": catalog.manifest_sha256,
        "fetched_at": source.operator_time(),
        "source_consistency": (
            "offline_not_checked"
            if snapshot is not None
            else "two_reconciled_full_scans"
            if reconciled
            else "two_matching_full_scans"
        ),
        "document_count": len(catalog.documents),
        "source_observation": _observation(
            "complete_online" if snapshot is None else "unknown_offline",
            snapshot_sha,
            run_id,
            interval,
        ),
    }
    _validate_observation(
        latest["source_observation"], latest, latest["fetched_at"]
    )
    return built, bundle_path, catalog, snapshot_path, latest


def _profile_baseline_content(manifest):
    value = dict(manifest)
    value.pop("bundle_id")
    value["builder"] = dict(value["builder"])
    value["builder"].pop("source_sha256")
    return source.canonical(value)


def _profile_baseline_manifest(descriptor, path, expected):
    from search.operations.documents.enrichment import EnrichmentError

    raw = storage.file_bytes(
        descriptor,
        "bundle-manifest.json",
        mode=0o400,
        limit=MAX_MANIFEST_BYTES,
    )
    private_io.verify_directory(descriptor, path, mode=0o500)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise EnrichmentError("document_enrichment_source_mismatch")
    return source.strict_json(raw)


@contextmanager
def _profile_baseline(built, captured_bundle, profile_set):
    if captured_bundle is None:
        yield Path(built["bundle_path"]), built["manifest_sha256"], {}
        return
    from search.operations.documents import enrichment, sets

    record, _ = sets.read(profile_set)
    manifest_sha256 = record["catalog_manifest_sha256"]
    captured_bundle = storage.real_path(captured_bundle)
    descriptor = private_io.open_directory(captured_bundle, mode=0o500)
    try:
        CatalogBundle.load(
            captured_bundle, expected_manifest_sha256=manifest_sha256
        )
        captured = _profile_baseline_manifest(
            descriptor, captured_bundle, manifest_sha256
        )
        metadata_bundle = Path(built["bundle_path"])
        metadata_descriptor = private_io.open_directory(
            metadata_bundle, mode=0o500
        )
        try:
            metadata = _profile_baseline_manifest(
                metadata_descriptor,
                metadata_bundle,
                built["manifest_sha256"],
            )
        finally:
            os.close(metadata_descriptor)
        if _profile_baseline_content(captured) != _profile_baseline_content(
            metadata
        ):
            raise enrichment.EnrichmentError(
                "document_enrichment_source_mismatch"
            )
        yield (
            captured_bundle,
            manifest_sha256,
            {
                "profile_baseline_manifest_sha256": manifest_sha256,
                "metadata_baseline_manifest_sha256": built["manifest_sha256"],
            },
        )
        _profile_baseline_manifest(
            descriptor, captured_bundle, manifest_sha256
        )
    finally:
        os.close(descriptor)


def _failure_details(error):
    if isinstance(error, (source.MetadataSourceError, ObservationError)):
        code = error.code
        if type(code) is not str or code not in FAILURE_DESCRIPTIONS:
            code = "source_invalid"
        label = (
            "MetadataSourceError"
            if isinstance(error, source.MetadataSourceError)
            else "ObservationError"
        )
        return code, label
    if isinstance(error, TimeoutError) or (
        isinstance(error, urllib.error.URLError)
        and isinstance(error.reason, TimeoutError)
    ):
        return "timeout", "TimeoutError"
    if isinstance(error, OSError):
        return "io_failure", "OSError"
    if isinstance(error, ValueError):
        label = (
            "SyncError"
            if isinstance(error, storage.SyncError)
            else "ValueError"
        )
        return "sync_invalid", label
    return "unexpected_failure", "Exception"


def failure_diagnostic(error):
    """Return closed fields for a sync failure, without exception text."""
    code, _ = _failure_details(error)
    fields: dict[str, object] = {
        "error_code": code,
        "error_description": FAILURE_DESCRIPTIONS[code],
    }
    download = getattr(error, "_metadata_download", None)
    if type(download) is _Download:
        return {**fields, **download.receipt_fields()}
    if type(error) is source.MetadataSourceError:
        fields.update(retry_count=0, retry_reasons=[])
    checks = getattr(error, "count_checks", None)
    if checks is not None:
        fields["source_count_checks"] = checks
    return fields


def known_failure_diagnostic(error):
    if type(error) in (
        source.MetadataSourceError,
        MetadataDownloadError,
        ObservationError,
    ):
        return failure_diagnostic(error)
    return {}


def _profile_keys(bundle):
    return {
        (row["dataset_id"], profile["resource_id"])
        for row in bundle.documents
        for profile in row["resource_context"]
    }


def _unchanged_profile_evidence(routed_bundle, built, catalog):
    from search.operations.documents.enrichment import EnrichmentError

    path, origin = routed_bundle
    descriptor = private_io.open_directory(path, mode=0o500)
    try:
        manifest = _profile_baseline_manifest(
            descriptor, path, origin.manifest_sha256
        )
    finally:
        os.close(descriptor)
    artifacts = manifest["artifacts"]
    source_descriptor = artifacts["source.jsonl.gz"]
    if source_descriptor != built["manifest"]["artifacts"]["source.jsonl.gz"]:
        raise EnrichmentError("document_enrichment_source_mismatch")
    keys = _profile_keys(origin)
    if keys != _profile_keys(catalog):
        raise EnrichmentError("document_enrichment_coverage_mismatch")
    return {
        "origin_manifest_sha256": origin.manifest_sha256,
        "target_manifest_sha256": catalog.manifest_sha256,
        "source_snapshot_artifact_sha256": source_descriptor["sha256"],
        "origin_resource_context_sha256": artifacts[RESOURCE_CONTEXT_NAME][
            "sha256"
        ],
        "baseline_count": len(keys),
    }


def _build_with_profiles(
    target,
    snapshot_path,
    built,
    catalog,
    *,
    profile_files,
    profile_set,
    profile_baseline_bundle,
    routed_bundle: tuple[Path, CatalogBundle] | None,
    require_unchanged_profiles,
    deadline,
):
    if routed_bundle is None and not (
        profile_files or profile_set is not None
    ):
        return (
            built,
            catalog,
            {
                "selected_count": 0,
                "included_count": 0,
                "skipped_count": 0,
                "resources": [],
            },
        )

    from search.operations.documents import enrichment

    if routed_bundle is not None:
        context, report = enrichment.carry_forward(
            *routed_bundle, built, catalog
        )
        enriched = (
            target.build(
                snapshot_path,
                resource_context=context,
                resource_context_is_sealed=True,
            )
            if context
            else built
        )
    else:
        # Explicit admission is per request, including metadata TTL hits.
        with _profile_baseline(
            built, profile_baseline_bundle, profile_set
        ) as (profile_bundle, profile_manifest, baseline_report):
            context, report = enrichment.load_profiles(
                profile_files,
                profile_bundle,
                profile_manifest,
                snapshot_path,
                profile_set=profile_set,
                deadline=deadline,
            )
            report.update(baseline_report)
            enriched = target.build(snapshot_path, resource_context=context)
    if (
        enriched["manifest"]["artifacts"]["source.jsonl.gz"]
        != built["manifest"]["artifacts"]["source.jsonl.gz"]
    ):
        raise enrichment.EnrichmentError("document_enrichment_source_mismatch")
    if enriched is not built:
        catalog = CatalogBundle.load(
            Path(enriched["bundle_path"]),
            expected_manifest_sha256=enriched["manifest_sha256"],
        )
    if require_unchanged_profiles:
        report.update(
            _unchanged_profile_evidence(routed_bundle, enriched, catalog)
        )
    return enriched, catalog, report


def _validate_profile_selection(
    profile_files,
    profile_set,
    profile_baseline_bundle,
    carry_profiles,
    require_unchanged_profiles,
    baseline,
):
    if (
        not isinstance(profile_files, (list, tuple))
        or len(profile_files) > 20
        or profile_set is not None
        and not isinstance(profile_set, (str, Path))
        or profile_files
        and profile_set is not None
        or profile_baseline_bundle is not None
        and (
            not isinstance(profile_baseline_bundle, (str, Path))
            or profile_set is None
        )
        or type(carry_profiles) is not bool
        or type(require_unchanged_profiles) is not bool
        or require_unchanged_profiles
        and not carry_profiles
        or carry_profiles
        and (baseline is None or profile_files or profile_set is not None)
    ):
        raise storage.SyncError(
            "TTL, force or profile selection is outside its bounded policy"
        )


def _select_candidate(
    target,
    root_fd,
    folders,
    run_id,
    run_fd,
    download,
    snapshot,
    fetch,
    deadline,
    ttl_seconds,
    force,
):
    if snapshot is None and ttl_seconds > 0 and not force:
        candidate = _cached_candidate(
            target.cache_root, root_fd, folders, ttl_seconds
        )
        if candidate is not None:
            cache_hit, latest, snapshot_path, _, catalog = candidate
            if cache_hit:
                cache_used_at = source.operator_time()
                # Rebuild the metadata baseline before applying this run's
                # profile selection.
                built = target.build(snapshot_path)
                catalog = CatalogBundle.load(
                    Path(built["bundle_path"]),
                    expected_manifest_sha256=built["manifest_sha256"],
                )
                return (
                    built,
                    catalog,
                    snapshot_path,
                    latest,
                    cache_hit,
                    cache_used_at,
                )
    built, _, catalog, snapshot_path, latest = _stage_snapshot(
        target,
        root_fd,
        folders,
        run_id,
        run_fd,
        download,
        snapshot,
        fetch,
        deadline,
    )
    return built, catalog, snapshot_path, latest, False, None


def _ready_report(
    root,
    run_id,
    before,
    built,
    catalog,
    snapshot_path,
    latest,
    cache_hit,
    cache_used_at,
    decision_at,
    download,
    started,
    profile_report,
):
    return {
        "schema_version": 2,
        "status": "ready",
        "run_id": run_id,
        "snapshot_path": str(snapshot_path),
        "snapshot_sha256": latest["snapshot_sha256"],
        "bundle_path": built["bundle_path"],
        "bundle_id": catalog.bundle_id,
        "manifest_sha256": catalog.manifest_sha256,
        "document_count": len(catalog.documents),
        "cache_hit": cache_hit,
        "bundle_created": built["created"] if built else False,
        "unchanged": before is not None
        and before.bundle_id == catalog.bundle_id
        and before.manifest_sha256 == catalog.manifest_sha256,
        "source_endpoint": source.ENDPOINT,
        "source_consistency": latest["source_consistency"],
        "fetched_at": latest["fetched_at"],
        "source_observation": latest["source_observation"],
        "decision_at": decision_at,
        "cache_used_at": cache_used_at,
        **download.receipt_fields(),
        "geometry_budget": built["geometry_budget"],
        "diff": compare(before, catalog),
        "elapsed_seconds": time.monotonic() - started,
        "receipt_path": str(root / "runs" / run_id / "result.json"),
        "promotion_allowed": False,
        "live_index_modified": False,
        "models_called": False,
        "resource_profiles": profile_report,
    }


def _record_failure(run_fd, error, download):
    error._metadata_download = download
    code, error_type = _failure_details(error)
    storage.write_record(
        run_fd,
        "failure.json",
        {
            "schema_version": 2,
            "status": "quarantined",
            "error_type": error_type,
            "failure_code": code,
            "error_description": FAILURE_DESCRIPTIONS[code],
            **download.receipt_fields(),
            "promotion_allowed": False,
            "live_index_modified": False,
        },
    )


def sync(
    cache_root,
    *,
    baseline=None,
    snapshot=None,
    ttl_seconds=0,
    force=False,
    fetch=None,
    profile_files=(),
    profile_set=None,
    profile_baseline_bundle=None,
    carry_profiles=False,
    require_unchanged_profiles=False,
    retry_source=False,
    outer_deadline=None,
):
    """Stage an immutable snapshot, bundle, and change report.

    Pass a baseline as (sealed_bundle_path, manifest_sha256).
    """
    if (
        type(ttl_seconds) not in (int, float)
        or not math.isfinite(ttl_seconds)
        or not 0 <= ttl_seconds <= MAX_TTL_SECONDS
        or type(force) is not bool
    ):
        raise storage.SyncError("TTL or force is outside its bounded policy")
    _validate_profile_selection(
        profile_files,
        profile_set,
        profile_baseline_bundle,
        carry_profiles,
        require_unchanged_profiles,
        baseline,
    )
    if snapshot is not None and fetch is not None:
        raise storage.SyncError(
            "offline snapshot and network fetch are mutually exclusive"
        )
    # Refuse bad active identity before any network request.
    before = _baseline(baseline)
    routed_bundle = (
        (Path(baseline[0]), before)
        if carry_profiles and baseline is not None and before is not None
        else None
    )
    started = time.monotonic()
    download_deadline = started + (
        RETRY_DOWNLOAD_BUDGET_SECONDS
        if retry_source
        else DOWNLOAD_BUDGET_SECONDS
    )
    deadline = download_deadline + LOCAL_BUILD_BUDGET_SECONDS
    if outer_deadline is not None:
        deadline = min(deadline, outer_deadline)
    download = _Download(min(download_deadline, deadline), retry=retry_source)
    if not isinstance(cache_root, storage.CatalogTarget):
        cache_root = storage.CatalogTarget(Path(cache_root))
    with locked_cache(cache_root.cache_root) as (root, root_fd, folders):
        run_id, run_fd = _open_run(folders["runs"])
        try:
            storage.write_record(
                run_fd, "started.json", {"schema_version": 2, "run_id": run_id}
            )
            built, catalog, snapshot_path, latest, cache_hit, cache_used_at = (
                _select_candidate(
                    cache_root,
                    root_fd,
                    folders,
                    run_id,
                    run_fd,
                    download,
                    snapshot,
                    fetch,
                    deadline,
                    ttl_seconds,
                    force,
                )
            )
            built, catalog, profile_report = _build_with_profiles(
                cache_root,
                snapshot_path,
                built,
                catalog,
                profile_files=profile_files,
                profile_set=profile_set,
                profile_baseline_bundle=profile_baseline_bundle,
                routed_bundle=routed_bundle,
                require_unchanged_profiles=require_unchanged_profiles,
                deadline=deadline,
            )
            latest = {
                **latest,
                "run_id": run_id,
                "bundle_id": catalog.bundle_id,
                "manifest_sha256": catalog.manifest_sha256,
            }
            decision_at = source.operator_time()
            _validate_observation(
                latest["source_observation"], latest, decision_at
            )
            _check_deadline(deadline)
            _verify_cache_directories(root, root_fd, folders, run_id, run_fd)
            report = _ready_report(
                root,
                run_id,
                before,
                built,
                catalog,
                snapshot_path,
                latest,
                cache_hit,
                cache_used_at,
                decision_at,
                download,
                started,
                profile_report,
            )
            _receipt_times(report, latest, decision_at)
            storage.write_record(run_fd, "result.json", report)
            storage.write_record(root_fd, "latest.json", latest, replace=True)
            return report
        except Exception as error:
            _record_failure(run_fd, error, download)
            raise
        finally:
            os.close(run_fd)
