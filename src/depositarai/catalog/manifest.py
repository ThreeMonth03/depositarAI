"""Verify the manifest and read the artifacts it authenticates."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from depositarai.serialization import strict_json

from . import layout, steps
from .codec import (
    RecordedEmbeddingIdentity,
    _exact_int,
    _exact_json_equal,
    _strict_json,
    manifest_line,
    verify_bundle_identity,
)
from .errors import BundleError, ProtocolError
from .metadata import MAX_RESOURCES
from .policy import (
    INFERRED_CONDITION_ROWS,
    MAX_DOCUMENTS,
    SHA256_RE,
    bundle_recipe_version,
    valid_bundle_builder,
)
from .sealed import check_directory, read_artifact, read_sealed_file

_MANIFEST_KEYS = frozenset(
    (
        "schema_version",
        "bundle_format",
        "bundle_id",
        "artifacts",
        "dataset_count",
        "resource_count",
        "dataset_ids_sha256",
        "builder",
        "policy",
        "normalization_counters",
    )
)

_ARTIFACT_KEYS = frozenset(
    (
        "sha256",
        "bytes",
        "expanded_bytes",
        "records",
        "schema_version",
        "media_type",
    )
)

_NORMALIZATION_COUNTERS = frozenset(
    {
        "html_fields_cleaned",
        "control_characters_removed",
        "bidi_characters_removed",
        "truncated_fields",
        "normalized_fields",
        "duplicate_list_items_removed",
        "fess_email_addresses_redacted",
        "fess_fields_truncated_after_redaction",
        "fess_important_content_truncated",
        "fess_content_truncated",
        "fess_duplicate_list_items_removed_after_redaction",
        "bbox_absent",
        "bbox_partial",
        "bbox_invalid",
        "bbox_complete",
        "extent_geometry",
        "extent_bbox_derived",
        "extent_file_coordinates",
        "extent_inferred_region",
        "extent_unknown",
        "extent_invalid_geometry",
        "temporal_absent",
        "temporal_partial",
        "temporal_complete",
        INFERRED_CONDITION_ROWS,
    }
)


def _read_manifest(
    directory: Path, expected_manifest_sha256: str
) -> Mapping[str, Any]:
    manifest_raw = read_sealed_file(
        directory / layout.MANIFEST_NAME,
        max_bytes=layout.MAX_MANIFEST_BYTES,
    )
    if hashlib.sha256(manifest_raw).hexdigest() != expected_manifest_sha256:
        raise BundleError("catalog bundle manifest digest mismatch")
    try:
        manifest = _strict_json(manifest_line(manifest_raw))
    except ProtocolError:
        raise BundleError(
            "catalog bundle manifest JSON is malformed"
        ) from None
    if not isinstance(manifest, Mapping) or set(manifest) != _MANIFEST_KEYS:
        raise BundleError("catalog bundle manifest shape is invalid")
    return manifest


def _manifest_header_valid(
    manifest: Mapping[str, Any], directory: Path
) -> bool:
    bundle_id = manifest.get("bundle_id")
    artifacts = manifest.get("artifacts")
    return (
        _exact_int(manifest.get("schema_version"), minimum=1, maximum=1)
        and manifest.get("bundle_format") == "depositar-public-metadata-v3"
        and isinstance(bundle_id, str)
        and SHA256_RE.fullmatch(bundle_id) is not None
        and directory.name == "sha256-" + bundle_id
        and isinstance(artifacts, Mapping)
        and set(artifacts) == set(layout.ARTIFACT_NAMES)
        and _exact_int(
            manifest.get("dataset_count"), minimum=1, maximum=MAX_DOCUMENTS
        )
        and _exact_int(
            manifest.get("resource_count"),
            maximum=MAX_DOCUMENTS * MAX_RESOURCES,
        )
        and isinstance(manifest.get("dataset_ids_sha256"), str)
        and SHA256_RE.fullmatch(manifest["dataset_ids_sha256"]) is not None
    )


def _manifest_counters_valid(manifest: Mapping[str, Any]) -> bool:
    counters = manifest.get("normalization_counters")
    return (
        isinstance(counters, Mapping)
        and set(counters).issubset(_NORMALIZATION_COUNTERS | steps.reasons())
        and all(
            isinstance(key, str) and _exact_int(value, minimum=0)
            for key, value in counters.items()
        )
        and sum(
            counters.get("bbox_" + status, 0)
            for status in ("absent", "partial", "invalid", "complete")
        )
        == manifest.get("dataset_count")
        and sum(
            counters.get("temporal_" + status, 0)
            for status in ("absent", "partial", "complete")
        )
        == manifest.get("dataset_count")
        and _extent_totals_valid(counters, manifest["dataset_count"])
        and counters.get(INFERRED_CONDITION_ROWS, manifest["dataset_count"])
        == manifest["dataset_count"]
    )


def _extent_totals_valid(counters: Mapping[str, int], count: int) -> bool:
    totals = [
        counters.get("extent_" + key, 0)
        for key in (
            "geometry",
            "inferred_region",
            "unknown",
            "bbox_derived",
            "file_coordinates",
        )
    ]
    return sum(totals) in (0, count) and (
        counters.get("extent_invalid_geometry", 0) <= totals[2] + totals[3]
    )


def _validate_manifest_values(
    manifest: Mapping[str, Any], directory: Path
) -> None:
    if not (
        _manifest_header_valid(manifest, directory)
        and valid_bundle_builder(manifest.get("builder"))
        and _exact_json_equal(manifest.get("policy"), layout.POLICY)
        and _manifest_counters_valid(manifest)
    ):
        raise BundleError("catalog bundle manifest values are invalid")


def _validate_artifact_descriptor(
    name: str, descriptor: Any, dataset_count: int
) -> None:
    if (
        not isinstance(descriptor, Mapping)
        or set(descriptor) != _ARTIFACT_KEYS
    ):
        raise BundleError("catalog artifact descriptor shape is invalid")
    if (
        not isinstance(descriptor.get("sha256"), str)
        or SHA256_RE.fullmatch(descriptor["sha256"]) is None
        or not _exact_int(
            descriptor.get("bytes"),
            minimum=1,
            maximum=layout.MAX_ARTIFACT_COMPRESSED_BYTES,
        )
        or not _exact_int(
            descriptor.get("expanded_bytes"),
            minimum=2,
            maximum=layout.MAX_ARTIFACT_EXPANDED_BYTES,
        )
        or not _exact_int(
            descriptor.get("records"), minimum=1, maximum=MAX_DOCUMENTS
        )
        or descriptor["records"] != dataset_count
        or not _exact_int(
            descriptor.get("schema_version"),
            minimum=layout.ARTIFACT_VERSIONS[name],
            maximum=layout.ARTIFACT_VERSIONS[name],
        )
        or descriptor.get("media_type") != "application/x-ndjson+gzip"
    ):
        raise BundleError("catalog artifact descriptor values are invalid")


class BundleFiles(NamedTuple):
    manifest: Mapping[str, Any]
    recipe_version: int | None
    lines: dict[str, list[bytes]]
    embedding_identity: RecordedEmbeddingIdentity | None


def read_bundle_files(
    directory: str | Path,
    expected_manifest_sha256: str,
    expected_recipe_version: int | None,
) -> BundleFiles:
    """Check the binding and all files before decoding any dataset."""
    if SHA256_RE.fullmatch(expected_manifest_sha256 or "") is None:
        raise BundleError("expected manifest digest is malformed")
    directory = Path(directory)
    check_directory(directory)
    manifest = _read_manifest(directory, expected_manifest_sha256)
    _validate_manifest_values(manifest, directory)
    recipe_version = bundle_recipe_version(
        manifest["builder"]["source_sha256"]
    )
    if expected_recipe_version is not None and not _exact_json_equal(
        recipe_version, expected_recipe_version
    ):
        raise BundleError("catalog bundle recipe version mismatch")
    verify_bundle_identity(manifest)

    artifacts = manifest["artifacts"]
    artifact_lines: dict[str, list[bytes]] = {}
    embedding_identity = None
    for name in layout.ARTIFACT_NAMES:
        descriptor = artifacts.get(name)
        _validate_artifact_descriptor(
            name, descriptor, manifest["dataset_count"]
        )
        artifact_lines[name], recorded = read_artifact(
            directory / name, descriptor
        )
        if recorded is not None:
            embedding_identity = recorded
    return BundleFiles(
        manifest, recipe_version, artifact_lines, embedding_identity
    )


def verified_rows(
    directory: Path, manifest_sha256: str, name: str
) -> Iterator[Any]:
    """Reread one artifact of a bundle already checked by CatalogBundle."""
    manifest = _read_manifest(directory, manifest_sha256)
    lines, _ = read_artifact(directory / name, manifest["artifacts"][name])
    return map(strict_json, lines)
