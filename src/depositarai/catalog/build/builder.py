"""Build and atomically publish an immutable public metadata bundle."""

import contextlib
import os
from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any, Optional

from depositarai.catalog import layout, metadata
from depositarai.catalog import policy as catalog_policy
from depositarai.catalog.codec import EmbeddingIdentity
from depositarai.catalog.presentation import repeated_descriptions
from depositarai.catalog.provenance import source_has_resources

from . import codec, identity, normalize, policy, snapshot, storage


def _make_manifest(
    artifacts: Mapping[str, Mapping[str, Any]],
    dataset_ids: Sequence[str],
    resource_count: int,
    counters: Mapping[str, Any],
) -> tuple[dict[str, Any], bytes, str]:
    ids_payload = b"".join(
        identifier.encode("ascii") + b"\n" for identifier in dataset_ids
    )
    producer = catalog_policy.recipe_source_identity(identity.RECIPE_VERSION)
    core: dict[str, Any] = {
        "schema_version": 1,
        "bundle_format": "depositar-public-metadata-v3",
        "artifacts": dict(artifacts),
        "dataset_count": len(dataset_ids),
        "resource_count": resource_count,
        "dataset_ids_sha256": codec.sha256_bytes(ids_payload),
        "builder": {
            "name": catalog_policy.BUNDLE_BUILDER_NAME,
            "source_sha256": producer,
            "python_minimum": "3.9",
        },
        "policy": deepcopy(layout.POLICY),
        "normalization_counters": dict(sorted(counters.items())),
    }
    bundle_digest = codec.sha256_bytes(codec.canonical_json(core))
    manifest = dict(core)
    manifest["bundle_id"] = bundle_digest
    manifest_bytes = codec.canonical_json(manifest) + b"\n"
    return manifest, manifest_bytes, bundle_digest


def _normalize_records(
    raw_records: Sequence[dict[str, Any]],
    resource_context: Mapping[str, Sequence[Mapping[str, Any]]] | None,
    resource_context_is_sealed: bool,
):
    """Normalize unique records with context and deterministic ordering."""
    if resource_context is not None and not isinstance(
        resource_context, Mapping
    ):
        raise policy.BundleError(
            "resource context selection must be a dataset map"
        )
    selected_context = (
        {} if resource_context is None else dict(resource_context)
    )
    counters: dict[str, Any] = {}
    normalized: list[
        tuple[
            str,
            str,
            dict[str, Any],
            dict[str, Any],
            dict[str, Any],
            dict[str, Any],
        ]
    ] = []
    seen_ids = set()
    seen_urls = set()
    geometry_fallback_ids = []
    for raw_record in raw_records:
        dataset_id, dataset_url, corpus = metadata.clean_package(
            raw_record, counters, geometry_fallback_ids=geometry_fallback_ids
        )
        if dataset_id in seen_ids:
            raise policy.BundleError("duplicate dataset UUID: %s" % dataset_id)
        if dataset_url in seen_urls:
            raise policy.BundleError("duplicate normalized dataset URL")
        seen_ids.add(dataset_id)
        seen_urls.add(dataset_url)
        enrichment = normalize.resource_enrichment(
            corpus,
            selected_context.pop(dataset_id, []),
            counters,
            sealed=resource_context_is_sealed,
        )
        if not source_has_resources(
            raw_record.get("resources") or (),
            [entry["context"] for entry in enrichment],
        ):
            raise policy.BundleError(
                "resource context does not match its dataset resource"
            )
        metadata.fill_gaps(
            raw_record,
            corpus,
            counters,
            files=[entry["index_text"] for entry in enrichment],
        )
        fess = normalize.fess_document(
            corpus, counters, resource_context=enrichment
        )
        context_row = {
            "schema_version": 1,
            "dataset_id": dataset_id,
            "resources": enrichment,
        }
        normalized.append(
            (
                dataset_id,
                dataset_url,
                raw_record,
                corpus,
                fess,
                context_row,
            )
        )
    if selected_context:
        raise policy.BundleError(
            "resource context references an unknown dataset"
        )
    normalized.sort(key=lambda item: item[0])
    repeated = repeated_descriptions(
        [item[3] for item in normalized], identity.RECIPE_VERSION
    )
    for identifier, _, _, corpus, _, _ in normalized:
        if identifier in repeated:
            corpus["repeated_descriptions"] = repeated[identifier]
    return normalized, counters, geometry_fallback_ids


def build_bundle(
    input_path: os.PathLike,
    output_root: os.PathLike,
    *,
    resource_context: Optional[
        Mapping[str, Sequence[Mapping[str, Any]]]
    ] = None,
    resource_context_is_sealed: bool = False,
    recipe_version: Optional[int] = None,
    embedding_identity: Optional[EmbeddingIdentity] = None,
) -> dict[str, Any]:
    """Validate *input_path* and atomically publish a deterministic bundle.

    Callers may supply already normalized profiles from a verified bundle.
    These entries still undergo schema validation and candidate binding.
    If a caller names a recipe version, it must be the one of this program.
    An embedding pipeline can bind its identity to the sealed source artifact.
    """
    identity.validate_recipe_version(recipe_version)

    source = storage._absolute_without_resolving(input_path)
    root = storage._absolute_without_resolving(output_root)
    root_descriptor = storage._open_output_root(root)
    lock_descriptor: Optional[int] = None
    staging_name: Optional[str] = None
    staging_descriptor: Optional[int] = None
    try:
        try:
            common_path = os.path.commonpath((source, root))
        except ValueError as exc:
            raise policy.BundleError(
                "source and output root are incompatible"
            ) from exc
        if common_path == root:
            raise policy.BundleError(
                "source must not be inside the output root"
            )

        lock_descriptor = storage._open_lock(root_descriptor)
        raw_records = snapshot.load_source(source)
        normalized, counters, geometry_fallback_ids = _normalize_records(
            raw_records, resource_context, resource_context_is_sealed
        )

        dataset_ids = [item[0] for item in normalized]
        source_rows = [item[2] for item in normalized]
        corpus_rows = [item[3] for item in normalized]
        fess_rows = [item[4] for item in normalized]
        context_rows = [item[5] for item in normalized]
        resource_count = sum(item["resource_count"] for item in corpus_rows)

        staging_name, staging_descriptor = storage._make_staging_directory(
            root_descriptor
        )
        artifact_rows: Sequence[
            tuple[
                str,
                Sequence[Mapping[str, Any]],
                Optional[EmbeddingIdentity],
            ]
        ] = (
            (layout.SOURCE_NAME, source_rows, embedding_identity),
            (layout.CORPUS_NAME, corpus_rows, None),
            (layout.DOCUMENTS_NAME, fess_rows, None),
            (layout.RESOURCE_CONTEXT_NAME, context_rows, None),
        )
        artifacts: dict[str, dict[str, Any]] = {}
        for name, rows, recorded in artifact_rows:
            expanded_bytes = storage.write_gzip_jsonl(
                staging_descriptor, name, rows, embedding_identity=recorded
            )
            artifacts[name] = storage._artifact_description(
                staging_descriptor,
                name,
                len(rows),
                layout.ARTIFACT_VERSIONS[name],
                expanded_bytes,
            )
        manifest, manifest_bytes, bundle_digest = _make_manifest(
            artifacts, dataset_ids, resource_count, counters
        )
        storage._write_plain(
            staging_descriptor, layout.MANIFEST_NAME, manifest_bytes
        )
        storage._fsync_directory(staging_descriptor)
        os.fchmod(staging_descriptor, 0o500)
        storage._fsync_directory(staging_descriptor)
        # Re-hash every sealed artifact immediately before publication.  This
        # catches accidental same-UID mutation after the manifest descriptors
        # were constructed instead of publishing a self-inconsistent bundle.
        storage._verify_existing(staging_descriptor, manifest_bytes, artifacts)

        destination_name = "sha256-%s" % bundle_digest
        try:
            storage._publish_directory(
                root_descriptor,
                staging_name,
                staging_descriptor,
                destination_name,
            )
        except FileExistsError:
            destination_descriptor = storage._open_child_directory(
                root_descriptor,
                destination_name,
                "bundle destination is not a safe directory",
            )
            try:
                storage._verify_existing(
                    destination_descriptor, manifest_bytes, artifacts
                )
            finally:
                os.close(destination_descriptor)
            storage._cleanup_directory_entry(
                root_descriptor, staging_name, staging_descriptor
            )
            created = False
        else:
            created = True
        staging_name = None
        storage._fsync_directory(root_descriptor)

        return {
            "bundle_id": manifest["bundle_id"],
            "manifest_sha256": codec.sha256_bytes(manifest_bytes),
            "bundle_path": str(Path(root, destination_name)),
            "created": created,
            "dataset_count": len(dataset_ids),
            "resource_count": resource_count,
            "geometry_budget": {
                "fallbacks": len(geometry_fallback_ids),
                "fallback_dataset_ids": sorted(geometry_fallback_ids)[:20],
            },
            "manifest": manifest,
        }
    finally:
        if staging_name is not None and staging_descriptor is not None:
            with contextlib.suppress(OSError):
                storage._cleanup_directory_entry(
                    root_descriptor, staging_name, staging_descriptor
                )
        if staging_descriptor is not None:
            os.close(staging_descriptor)
        if lock_descriptor is not None:
            os.close(lock_descriptor)
        os.close(root_descriptor)
