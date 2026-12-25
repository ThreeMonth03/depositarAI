"""Local metadata candidates; never promote a live service."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.shared.paths import repository_root
from depositarai.operations.shared.source_identity import (
    require_clean_revision,
)
from depositarai.site import SITE

from . import options
from . import sync as catalog_sync
from .errors import ProductLifecycleError
from .receipts import (
    StateStore,
    locked_state,
    operation,
    sync_failure_name,
)
from .storage import Baseline

ROOT = repository_root()


def revision(repo_root: Path = ROOT):
    return require_clean_revision(repo_root)


def _candidate(store: StateStore):
    value = store.read("candidate.json")
    keys = {
        "schema_version",
        "bundle_path",
        "bundle_id",
        "manifest_sha256",
        "document_count",
        "source_revision",
        "receipt_path",
    }
    if (
        type(value) is not dict
        or set(value) != keys
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or type(value["source_revision"]) is not str
        or re.fullmatch(r"[0-9a-f]{40}", value["source_revision"]) is None
        or type(value["bundle_id"]) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", value["bundle_id"])
        or type(value["document_count"]) is not int
    ):
        raise ProductLifecycleError("product_candidate_invalid")
    expected_path = (
        store.root / "cache/bundles" / ("sha256-" + value["bundle_id"])
    )
    if value["bundle_path"] != str(expected_path):
        raise ProductLifecycleError("product_candidate_path_invalid")
    bundle = CatalogBundle.load(
        expected_path, expected_manifest_sha256=value["manifest_sha256"]
    )
    if (
        bundle.bundle_id != value["bundle_id"]
        or len(bundle.documents) != value["document_count"]
    ):
        raise ProductLifecycleError("product_candidate_identity_mismatch")
    return value


def sync_metadata(
    state_root: str | Path,
    *,
    cache_ttl_seconds: int = 0,
    snapshot: str | Path | None = None,
    profile_files: Sequence[str | Path] = (),
    profile_set: str | Path | None = None,
    profile_baseline_bundle: str | Path | None = None,
    baseline: Baseline | tuple[str | Path, str] | None = None,
    repo_root: Path = ROOT,
    fetch: Callable[..., dict[str, Any]] | None = None,
):
    """Download two matching public scans or use one bounded offline snapshot.

    A previous *staged* bundle is only a diff baseline, not an active
    deployment. Every invocation returns the real bundle/manifest and source
    commit.
    """
    # A wrong option must not create the folder or use up a receipt.
    options.check_ttl(cache_ttl_seconds)
    options.check_profile_selection(
        profile_files, profile_set, profile_baseline_bundle
    )
    source_revision = revision(repo_root)
    publishing = False
    report = None

    def record_failure(operation_id: str, error: Exception):
        diagnostic = catalog_sync.failure_diagnostic(error)
        if report is not None:
            diagnostic.update(
                retry_count=report["retry_count"],
                retry_reasons=report["retry_reasons"],
            )
        store.write(
            sync_failure_name(operation_id),
            {
                "schema_version": 1,
                "operation_id": operation_id,
                "candidate_publish_started": publishing,
                **diagnostic,
            },
        )

    with (
        locked_state(state_root, create=True) as store,
        operation(
            store, source_revision, record_failure=record_failure
        ) as outcome,
    ):
        cache = store.root / "cache"
        os.close(private_io.open_directory(cache, create=True))
        comparison = "provided" if baseline is not None else "none"
        if baseline is None:
            try:
                old = _candidate(store)
            except FileNotFoundError:
                pass
            else:
                baseline = Path(old["bundle_path"]), old["manifest_sha256"]
                comparison = "previous_staged_metadata"
        report = catalog_sync.sync(
            cache,
            baseline=baseline,
            snapshot=snapshot,
            profile_files=profile_files,
            profile_set=profile_set,
            profile_baseline_bundle=profile_baseline_bundle,
            ttl_seconds=cache_ttl_seconds,
            fetch=fetch,
            # With a filter, only another download can settle a difference.
            retry_source=SITE.filter != "",
        )
        if revision(repo_root) != source_revision:
            raise ProductLifecycleError("product_invocation_source_changed")
        publishing = True
        _publish_candidate(store, source_revision, report)
        outcome.update(
            bundle_id=report["bundle_id"],
            manifest_sha256=report["manifest_sha256"],
        )
        return {
            **report,
            "source_revision": source_revision,
            "comparison_baseline": comparison,
            "active_changed": False,
        }


def _publish_candidate(
    store: StateStore, source_revision: str, report: Mapping[str, Any]
):
    value = {
        key: report[key]
        for key in (
            "bundle_path",
            "bundle_id",
            "manifest_sha256",
            "document_count",
            "receipt_path",
        )
    }
    store.write(
        "candidate.json",
        {"schema_version": 1, "source_revision": source_revision, **value},
        replace=True,
    )
