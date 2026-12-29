"""Carry the file texts of the last catalog, and add those of this night."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from depositarai.catalog.bundle import CatalogBundle

from . import storage
from .download import LOCAL_BUILD_BUDGET_SECONDS
from .snapshot import Candidate

if TYPE_CHECKING:
    from depositarai.operations.documents.pending_extraction import (
        PendingExtraction,
    )


@dataclass(frozen=True)
class ProfileSelection:
    carry_profiles: bool = False
    read_files: PendingExtraction | None = None


def check_profile_selection(
    profiles: ProfileSelection,
    baseline: storage.Baseline | tuple[str | Path, str] | None,
):
    if profiles.carry_profiles and baseline is None:
        raise storage.SyncError("carry_profiles: expected a baseline")
    if profiles.read_files is not None and not profiles.carry_profiles:
        raise storage.SyncError("read_files requires carry_profiles=True")


def apply_profiles(
    target: storage.CatalogTarget,
    candidate: Candidate,
    profiles: ProfileSelection,
    baseline: storage.Baseline | None,
    deadline: float,
):
    built, catalog = candidate.built, candidate.catalog
    snapshot_path = candidate.snapshot_path
    if baseline is None:
        return {}

    from depositarai.operations.documents import enrichment

    routed_bundle = baseline.path, baseline.catalog
    context, report = enrichment.carry_forward(*routed_bundle, built, catalog)
    if profiles.read_files is not None:
        report["files"] = profiles.read_files(
            routed_bundle,
            built,
            context,
            deadline - LOCAL_BUILD_BUDGET_SECONDS,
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
    if (
        enriched["manifest"]["artifacts"]["source.jsonl.gz"]
        != built["manifest"]["artifacts"]["source.jsonl.gz"]
    ):
        raise storage.SyncError("the file texts changed the source records")
    if enriched is not built:
        candidate.catalog = CatalogBundle.load(
            Path(enriched["bundle_path"]),
            expected_manifest_sha256=enriched["manifest_sha256"],
            retain_display=True,
        )
        candidate.built = enriched
    return report
