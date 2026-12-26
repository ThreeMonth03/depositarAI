"""Import explicit private profiles into the existing sealed catalog
builder.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog import metadata, provenance, resources
from depositarai.catalog.build import normalize, snapshot
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.catalog.layout import (
    MAX_ARTIFACT_EXPANDED_BYTES,
    RESOURCE_CONTEXT_NAME,
)
from depositarai.ckan_ids import CKAN_UUID
from depositarai.operations.documents import (
    controller,
    extractor,
    sets,
    source,
)
from depositarai.operations.metadata_sync import storage

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_FILE_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2})?(?:[.,][0-9]+)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)?\Z"
)
MAX_REPORT_BYTES = 3 * 1024**2
MAX_CONTEXT_BYTES = MAX_ARTIFACT_EXPANDED_BYTES
ERROR_CODES = frozenset(
    {
        "document_enrichment_profile_invalid",
        "document_enrichment_provenance_invalid",
        "document_enrichment_selection_invalid",
        "document_enrichment_source_mismatch",
        "document_enrichment_result_invalid",
        "document_enrichment_content_mismatch",
        "document_enrichment_limit_exceeded",
        "document_enrichment_deadline_exceeded",
    }
)


class EnrichmentError(ValueError):
    """An explicit profile does not match this catalog or extraction
    contract.
    """


def _read_profile(path: str | Path):
    try:
        return controller.read_named_record(
            path, "", controller.MAX_RECORD_BYTES
        )
    except (OSError, ValueError, TypeError, RecursionError) as error:
        raise EnrichmentError("document_enrichment_profile_invalid") from error


def check_files(
    profile_files: Sequence[str | Path],
    profile_set: str | Path | None,
    baseline_bundle: str | Path | None,
):
    """Read the chosen files, to refuse a wrong one before any download."""
    for path in profile_files:
        _profile_fields(_read_profile(path)[1])
    if profile_set is not None:
        record, _ = sets.read(profile_set)
        if baseline_bundle is not None:
            storage.bundle_manifest(
                baseline_bundle,
                record["catalog_manifest_sha256"],
                BundleError("catalog bundle manifest digest mismatch"),
            )


def _profile_fields(
    profile: Mapping[str, Any], manifest_sha256: str | None = None
):
    """Check a profile, and its catalog as soon as that is known."""
    if (
        type(profile) is not dict
        or set(profile)
        != {"schema_version", "source", "extractor", "policy", "result"}
        or type(profile["schema_version"]) is not int
        or profile["schema_version"] != 1
    ):
        raise EnrichmentError("document_enrichment_profile_invalid")
    origin, tool, policy = (
        profile["source"],
        profile["extractor"],
        profile["policy"],
    )
    if (
        type(origin) is not dict
        or set(origin)
        != {
            "catalog_manifest_sha256",
            "dataset_id",
            "resource_id",
            "url_sha256",
            "content_sha256",
            "bytes",
            "acquired_at",
            "complete",
        }
        or manifest_sha256 not in (None, origin["catalog_manifest_sha256"])
        or origin["complete"] is not True
        or any(
            type(origin[key]) is not str
            or _SHA256.fullmatch(origin[key]) is None
            for key in (
                "catalog_manifest_sha256",
                "url_sha256",
                "content_sha256",
            )
        )
        or any(
            type(origin[key]) is not str
            or CKAN_UUID.fullmatch(origin[key]) is None
            for key in ("dataset_id", "resource_id")
        )
        or type(origin["bytes"]) is not int
        or not 1 <= origin["bytes"] <= source.MAX_FILE_BYTES
        or type(origin["acquired_at"]) is not int
        or origin["acquired_at"] < 0
    ):
        raise EnrichmentError("document_enrichment_provenance_invalid")
    if (
        type(tool) is not dict
        or set(tool) != {"image_id", "source_sha256"}
        or type(tool["source_sha256"]) is not str
        or _SHA256.fullmatch(tool["source_sha256"]) is None
        or type(tool["image_id"]) is not str
        or re.fullmatch(r"sha256:[0-9a-f]{64}", tool["image_id"]) is None
        or type(policy) is not dict
        or set(policy) != {"encoding", "header_policy"}
        or type(policy["encoding"]) is not str
        or policy["encoding"] not in controller.ENCODINGS
        or type(policy["header_policy"]) is not str
        or policy["header_policy"] not in controller.HEADER_POLICIES
    ):
        raise EnrichmentError("document_enrichment_provenance_invalid")


def _check_deadline(deadline: float | None):
    if deadline is not None and time.monotonic() >= deadline:
        raise EnrichmentError("document_enrichment_deadline_exceeded")


def _references(
    paths: Sequence[str | Path],
    profile_set: str | Path | None,
    manifest_sha256: str,
    deadline: float | None,
):
    if not isinstance(paths, (list, tuple)) or (
        paths and profile_set is not None
    ):
        raise EnrichmentError("document_enrichment_selection_invalid")
    if profile_set is not None:
        record, digest = sets.read(profile_set)
        if record["catalog_manifest_sha256"] != manifest_sha256:
            raise EnrichmentError("document_enrichment_provenance_invalid")
        references = [
            {
                **row,
                "path": Path(profile_set).parent
                / "profiles"
                / (row["profile_sha256"] + ".json"),
            }
            for row in record["profiles"]
        ]
        return references, record["failures"], digest, record["source_sha256"]
    if not 1 <= len(paths) <= controller.MAX_RESOURCES:
        raise EnrichmentError("document_enrichment_selection_invalid")
    references = []
    # Only identity references survive this bounded discovery pass. Profile
    # text
    # is reread and authenticated when consumed, never accumulated across a
    # set.
    for path in paths:
        _check_deadline(deadline)
        digest, profile = _read_profile(path)
        _profile_fields(profile, manifest_sha256)
        references.append(
            {
                "dataset_id": profile["source"]["dataset_id"],
                "resource_id": profile["source"]["resource_id"],
                "profile_sha256": digest,
                "path": path,
            }
        )
    return references, [], None, None


def _source_sha256(bundle_path: str | Path, manifest_sha256: str):
    mismatch = EnrichmentError("document_enrichment_source_mismatch")
    manifest = storage.bundle_manifest(
        bundle_path, manifest_sha256, mismatch, ValueError
    )
    return manifest["artifacts"]["source.jsonl.gz"]["sha256"]


def _grounded_selection(
    paths: Sequence[str | Path],
    bundle_path: str | Path,
    manifest_sha256: str,
    snapshot_path: str | Path,
    *,
    profile_set: str | Path | None,
    deadline: float | None,
):
    """Ground references and failures in the sealed catalog and snapshot."""
    references, failures, set_digest, source_digest = _references(
        paths, profile_set, manifest_sha256, deadline
    )
    identifiers = [row["resource_id"] for row in references + failures]
    if len(set(identifiers)) != len(identifiers):
        raise EnrichmentError("document_enrichment_selection_invalid")
    try:
        selected = controller._selected_resources(
            bundle_path,
            manifest_sha256,
            identifiers,
            max_resources=sets.MAX_SELECTED,
            metadata_only=True,
        )
    except controller.ProfileError as error:
        raise EnrichmentError(
            "document_enrichment_selection_invalid"
        ) from error
    if source_digest is not None and source_digest != _source_sha256(
        bundle_path, manifest_sha256
    ):
        raise EnrichmentError("document_enrichment_source_mismatch")
    _check_deadline(deadline)
    normalized = [
        (record, metadata.normalize_package(record, {})[2])
        for record in snapshot.load_source(str(snapshot_path))
    ]
    normalized.sort(key=lambda pair: pair[1]["dataset_id"])
    candidate = hashlib.sha256()
    for record, _ in normalized:
        candidate.update(private_io.canonical(record))
    sealed_source = controller._catalog_artifact(
        Path(bundle_path), manifest_sha256, "source.jsonl.gz"
    )
    if candidate.digest() != hashlib.sha256(sealed_source).digest():
        raise EnrichmentError("document_enrichment_source_mismatch")
    corpus = {item["dataset_id"]: item for _, item in normalized}
    for row, (dataset_id, _) in zip(references + failures, selected):
        if row["dataset_id"] != dataset_id:
            raise EnrichmentError("document_enrichment_source_mismatch")
    return references, failures, set_digest, selected, corpus


def _grounded_member(
    reference: Mapping[str, Any],
    dataset_id: str,
    resource: Mapping[str, Any],
    manifest_sha256: str,
):
    """Authenticate one reread profile and its resource-bound parser result."""
    digest, profile = _read_profile(reference["path"])
    _profile_fields(profile, manifest_sha256)
    if digest != reference["profile_sha256"] or any(
        profile["source"][key] != reference[key]
        for key in ("dataset_id", "resource_id")
    ):
        raise EnrichmentError("document_enrichment_provenance_invalid")
    origin, policy = profile["source"], profile["policy"]
    identity = source.source_identity(resource)
    if (
        origin["dataset_id"] != dataset_id
        or origin["url_sha256"] != identity["source_url_sha256"]
    ):
        raise EnrichmentError("document_enrichment_source_mismatch")
    try:
        result = extractor.validate_report(
            profile["result"],
            expected_format=identity["format"],
            header_policy=policy["header_policy"],
        )
    except (ValueError, TypeError) as error:
        raise EnrichmentError("document_enrichment_result_invalid") from error
    if result["input_sha256"] != origin["content_sha256"]:
        raise EnrichmentError("document_enrichment_content_mismatch")
    return digest, profile, origin, policy, identity, result


def _skip_reason(
    result: Mapping[str, Any],
    identity: Mapping[str, Any],
    policy: Mapping[str, Any],
):
    """Return the first ineligible text reason after result authentication."""
    reason = None
    if result["status"] != "ok":
        reason = result["status"]
    elif (
        identity["format"] == "CSV"
        and policy["header_policy"] != "first_record"
    ):
        reason = "csv_header_absent"
    elif identity["format"] == "CSV" and not result["columns"]:
        reason = "csv_columns_empty"
    elif identity["format"] == "PDF" and not result["text"].strip():
        reason = "pdf_text_empty"
    return reason


def _add_context(
    entries: list[dict[str, Any]], raw: dict[str, Any], context_bytes: int
):
    context_bytes += len(private_io.canonical(raw)) - 1 + bool(entries)
    if context_bytes > MAX_CONTEXT_BYTES:
        raise EnrichmentError("document_enrichment_limit_exceeded")
    entries.append(raw)
    entries.sort(key=lambda item: item["context"]["resource_id"])
    try:
        provenance.validate_enrichment_resources(entries)
    except ValueError as error:
        raise EnrichmentError(
            "document_enrichment_selection_invalid"
        ) from error
    return context_bytes


def load_profiles(
    paths: Sequence[str | Path],
    bundle_path: str | Path,
    manifest_sha256: str,
    snapshot_path: str | Path,
    *,
    profile_set: str | Path | None = None,
    deadline: float | None = None,
):
    """Return grounded enrichment plus an ID-only report; never fetch or parse
    files.

    Profiles must refer to the metadata-only bundle built from this exact
    snapshot. A frozen set may span execution batches; explicit files remain a
    small one-off selection. Neither path scans caches or performs resource IO.
    ``deadline`` is an optional absolute monotonic time, checked between
    profile reads.
    """
    if deadline is not None and (
        type(deadline) not in (int, float) or not math.isfinite(deadline)
    ):
        raise EnrichmentError("document_enrichment_selection_invalid")
    _check_deadline(deadline)
    references, failures, set_digest, selected, corpus = _grounded_selection(
        paths,
        bundle_path,
        manifest_sha256,
        snapshot_path,
        profile_set=profile_set,
        deadline=deadline,
    )
    context_bytes = sum(
        len(
            private_io.canonical(
                {
                    "schema_version": 1,
                    "dataset_id": dataset_id,
                    "resources": [],
                }
            )
        )
        for dataset_id in corpus
    )
    contexts, report = {}, []
    report_bytes = len(private_io.canonical(failures)) + 1024

    def report_row(row: Mapping[str, Any]):
        nonlocal report_bytes
        report_bytes += len(private_io.canonical(row))
        if report_bytes > MAX_REPORT_BYTES:
            raise EnrichmentError("document_enrichment_limit_exceeded")
        report.append(row)

    if context_bytes > MAX_CONTEXT_BYTES or report_bytes > MAX_REPORT_BYTES:
        raise EnrichmentError("document_enrichment_limit_exceeded")
    for reference, (dataset_id, resource) in zip(references, selected):
        _check_deadline(deadline)
        digest, profile, origin, policy, identity, result = _grounded_member(
            reference, dataset_id, resource, manifest_sha256
        )
        row = {
            "dataset_id": dataset_id,
            "resource_id": resource["id"],
            "profile_sha256": digest,
        }
        reason = _skip_reason(result, identity, policy)
        if reason:
            report_row({**row, "status": "skipped", "reason": reason})
            continue
        prepared = normalize.resource_profile_content(
            identity["format"],
            name=resource["name"],
            columns=result["columns"],
            text=result["text"],
            counters={},
        )
        if not prepared["index_text"]:
            report_row(
                {**row, "status": "skipped", "reason": "no_public_text"}
            )
            continue
        evidence = normalize.csv_evidence(result, prepared)
        raw = {
            "context": {
                "resource_id": resource["id"],
                "name": prepared["name"],
                "format": identity["format"],
                "url": resources.resource_url(
                    corpus[dataset_id]["url"], resource["id"]
                ),
                "columns": prepared["columns"],
                "excerpt": prepared["excerpt"],
                **evidence.get("context", {}),
            },
            "index_text": prepared["index_text"],
            **evidence.get("private", {}),
            "profile_sha256": digest,
            "source_manifest_sha256": manifest_sha256,
            "content_sha256": origin["content_sha256"],
            "extractor_image_id": profile["extractor"]["image_id"],
            "extractor_source_sha256": profile["extractor"]["source_sha256"],
            "acquired_at": origin["acquired_at"],
            "truncated": result["text_truncated"] or prepared["truncated"],
        }
        entries = contexts.setdefault(dataset_id, [])
        context_bytes = _add_context(entries, raw, context_bytes)
        report_row({**row, "status": "included"})
    _check_deadline(deadline)
    return contexts, {
        "selected_count": len(report) + len(failures),
        "included_count": sum(row["status"] == "included" for row in report),
        "skipped_count": sum(row["status"] == "skipped" for row in report),
        "resources": report,
        "failed_count": len(failures),
        "failures": failures,
        "profile_set_sha256": set_digest,
    }


def catalog_lines(bundle_path: str | Path, manifest_sha256: str, name: str):
    """Return the lines of one file of a sealed catalog, one per dataset."""
    raw = controller._catalog_artifact(
        Path(bundle_path), manifest_sha256, name
    )
    return raw.split(b"\n")[:-1]


def snapshot_resources(bundle_path: str | Path, manifest_sha256: str):
    """Return the files of each dataset, as the source describes them."""
    lines = catalog_lines(bundle_path, manifest_sha256, "source.jsonl.gz")
    return {
        row["id"].casefold(): {
            item.get("id"): item for item in row.get("resources") or []
        }
        for row in map(json.loads, lines)
    }


def file_timestamp(value: Any):
    """Parse a CKAN instant, treating an omitted offset as UTC."""
    # fromisoformat also accepts dates alone and normalizes offset minutes
    # above 59. The lexical check rules those out before calendar validation.
    if not isinstance(value, str) or not _FILE_TIMESTAMP.fullmatch(value):
        return None
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        return None
    return instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)


def version_signals(resource: Mapping[str, Any]):
    """Keep the optional CKAN version fields omitted from the corpus."""
    return resource.get("hash"), resource.get("metadata_modified")


def carry_identity(resource: Mapping[str, Any] | None):
    """Name a version of a file, or None if its entry can't tell it."""
    if resource is None:
        return None
    try:
        identity = source.source_identity(resource)
    except source.SourceError:
        return None
    if identity["declared_size"] is None or (
        file_timestamp(identity["declared_last_modified"]) is None
    ):
        return None
    return identity, *version_signals(resource)


def _carry_dataset(
    entries: Sequence[Mapping[str, Any]],
    before: Mapping[str, Mapping[str, Any]],
    after: Mapping[str, Mapping[str, Any]],
    dataset_url: str,
):
    carried = []
    for entry in entries:
        context = entry["context"]
        identifier = context["resource_id"]
        old, new = before[identifier], after.get(identifier)
        if new is None:
            continue
        old_identity, new_identity = carry_identity(old), carry_identity(new)
        if old_identity is None or new_identity is None:
            continue
        if old_identity != new_identity:
            continue
        try:
            url = resources.resource_url(dataset_url, identifier)
        except ValueError:
            # A renamed dataset can still fit when its file link no longer
            # does. Keep the metadata and drop this optional text.
            continue
        context = {**context, "url": url}
        truncated = entry["truncated"]
        if old.get("name") != new.get("name"):
            display = normalize.resource_profile_content(
                context["format"],
                name=new.get("name") or "",
                columns=[],
                text="",
                counters={},
            )
            context["name"] = display["name"]
            truncated = truncated or display["truncated"]
        carried.append({**entry, "context": context, "truncated": truncated})
    return carried


def carry_forward(
    bundle_path: str | Path,
    bundle: CatalogBundle,
    built: Mapping[str, Any],
    candidate: CatalogBundle,
):
    """Reuse admitted enrichment from the routed bundle after source checks.

    Both bundles have passed CatalogBundle.load. Read the exact artifact
    bytes through their pinned manifests again before using the profiles or
    source rows. The original extraction provenance remains on each entry.
    """
    routed_count = sum(
        len(row["resource_context"]) for row in bundle.documents
    )
    contexts = {}
    if routed_count:
        lines = catalog_lines(
            bundle_path, bundle.manifest_sha256, RESOURCE_CONTEXT_NAME
        )
        before = snapshot_resources(bundle_path, bundle.manifest_sha256)
        after = snapshot_resources(
            built["bundle_path"], candidate.manifest_sha256
        )
        urls = {row["dataset_id"]: row["url"] for row in candidate.documents}
        for row in map(json.loads, lines):
            identifier = row["dataset_id"]
            if row["resources"] and identifier in after:
                entries = _carry_dataset(
                    row["resources"],
                    before[identifier],
                    after[identifier],
                    urls[identifier],
                )
                if entries:
                    contexts[identifier] = entries
    carried_count = sum(map(len, contexts.values()))
    return contexts, {
        "selected_count": 0,
        "included_count": carried_count,
        "skipped_count": 0,
        "resources": [],
        "carried_count": carried_count,
        "missing_count": built["resource_count"] - carried_count,
        "discarded_count": routed_count - carried_count,
    }
