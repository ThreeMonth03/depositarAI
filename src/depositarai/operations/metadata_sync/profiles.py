"""Select and apply document profiles to a verified metadata baseline."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from depositarai import private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.serialization import compact_json

from . import storage
from .download import LOCAL_BUILD_BUDGET_SECONDS
from .snapshot import Candidate

if TYPE_CHECKING:
    from depositarai.operations.documents.pending_extraction import (
        PendingExtraction,
    )


@dataclass(frozen=True)
class ProfileSelection:
    profile_files: Sequence[str | Path] = ()
    profile_set: str | Path | None = None
    profile_baseline_bundle: str | Path | None = None
    carry_profiles: bool = False
    read_files: PendingExtraction | None = None


def check_profile_selection(
    profiles: ProfileSelection,
    baseline: storage.Baseline | tuple[str | Path, str] | None = None,
):
    profile_files = profiles.profile_files
    profile_set = profiles.profile_set
    profile_baseline_bundle = profiles.profile_baseline_bundle
    carry_profiles = profiles.carry_profiles
    paths = (str, Path)
    chosen = profile_files or profile_set is not None
    for rule, passed in {
        "profile_files: expected a list of at most 20": (
            isinstance(profile_files, (list, tuple))
            and len(profile_files) <= 20
        ),
        "profile_set: expected a path, and no profile_files": (
            profile_set is None
            or isinstance(profile_set, paths)
            and not profile_files
        ),
        "profile_baseline_bundle: expected a path, and a profile_set": (
            profile_baseline_bundle is None
            or isinstance(profile_baseline_bundle, paths)
            and profile_set is not None
        ),
        "carry_profiles: expected a baseline, and no other profiles": (
            carry_profiles is False
            or (carry_profiles is True and baseline is not None and not chosen)
        ),
        "read_files requires carry_profiles=True": (
            profiles.read_files is None or carry_profiles is True
        ),
    }.items():
        if not passed:
            raise storage.SyncError(rule)
    if chosen:
        # A wrong file must not be noticed only after the download.
        from depositarai.operations.documents import enrichment

        enrichment.check_files(
            profile_files, profile_set, profile_baseline_bundle
        )


def _profile_baseline_content(
    manifest: Mapping[str, Any], source_records_sha256: str
):
    value = dict(manifest)
    value.pop("bundle_id")
    value["builder"] = dict(value["builder"])
    value["builder"].pop("source_sha256")
    value["artifacts"] = dict(value["artifacts"])
    source_artifact = dict(value["artifacts"]["source.jsonl.gz"])
    source_artifact.pop("bytes")
    source_artifact["sha256"] = source_records_sha256
    value["artifacts"]["source.jsonl.gz"] = source_artifact
    return compact_json(value)


@contextmanager
def _profile_baseline(
    built: Mapping[str, Any],
    catalog: CatalogBundle,
    captured_bundle: str | Path | None,
    profile_set: str | Path | None,
):
    if captured_bundle is None or profile_set is None:
        yield Path(built["bundle_path"]), built["manifest_sha256"], {}
        return
    from depositarai.operations.documents import enrichment, sets

    record, _ = sets.read(profile_set)
    manifest_sha256 = record["catalog_manifest_sha256"]
    captured_bundle = storage.real_path(captured_bundle)
    mismatch = enrichment.EnrichmentError(
        "document_enrichment_source_mismatch"
    )
    descriptor = private_io.open_directory(captured_bundle, mode=0o500)
    try:
        captured_catalog = CatalogBundle.load(
            captured_bundle, expected_manifest_sha256=manifest_sha256
        )
        captured = storage.read_manifest(
            descriptor, captured_bundle, manifest_sha256, mismatch
        )
        metadata = storage.bundle_manifest(
            Path(built["bundle_path"]), built["manifest_sha256"], mismatch
        )
        if _profile_baseline_content(
            captured, captured_catalog.source_records_sha256
        ) != _profile_baseline_content(
            metadata, catalog.source_records_sha256
        ):
            raise mismatch
        yield (
            captured_bundle,
            manifest_sha256,
            {
                "profile_baseline_manifest_sha256": manifest_sha256,
                "metadata_baseline_manifest_sha256": built["manifest_sha256"],
            },
        )
        storage.read_manifest(
            descriptor, captured_bundle, manifest_sha256, mismatch
        )
    finally:
        os.close(descriptor)


def apply_profiles(
    target: storage.CatalogTarget,
    candidate: Candidate,
    profiles: ProfileSelection,
    baseline: storage.Baseline | None,
    deadline: float,
):
    built, catalog = candidate.built, candidate.catalog
    snapshot_path = candidate.snapshot_path
    routed_bundle = (baseline.path, baseline.catalog) if baseline else None
    if routed_bundle is None and not (
        profiles.profile_files or profiles.profile_set is not None
    ):
        return {
            "selected_count": 0,
            "included_count": 0,
            "skipped_count": 0,
            "resources": [],
        }

    from depositarai.operations.documents import enrichment

    if routed_bundle is not None:
        context, report = enrichment.carry_forward(
            *routed_bundle, built, catalog
        )
        if profiles.read_files is not None:
            report["files"] = profiles.read_files(
                routed_bundle,
                built,
                context,
                deadline - LOCAL_BUILD_BUDGET_SECONDS,
            )
            report["included_count"] = sum(map(len, context.values()))
            report["missing_count"] = (
                built["resource_count"] - report["included_count"]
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
            built,
            catalog,
            profiles.profile_baseline_bundle,
            profiles.profile_set,
        ) as (profile_bundle, profile_manifest, baseline_report):
            context, report = enrichment.load_profiles(
                profiles.profile_files,
                profile_bundle,
                profile_manifest,
                snapshot_path,
                profile_set=profiles.profile_set,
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
        candidate.catalog = CatalogBundle.load(
            Path(enriched["bundle_path"]),
            expected_manifest_sha256=enriched["manifest_sha256"],
        )
        candidate.built = enriched
    return report
