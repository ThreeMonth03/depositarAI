"""Validate sealed metadata bundles and their file/content identities."""

from __future__ import annotations

import gzip
import hashlib
import os
import stat
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as data_field
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from typing import Any, Optional

from depositarai.ckan_ids import CKAN_UUID
from depositarai.private_files import (
    identity,
    is_private_directory,
    is_private_file,
    unchanged,
)

from . import coverage, spatial, steps
from . import formats as format_contract
from . import resources as resource_contract
from .choices import CKAN_CHOICES, group_by_values
from .codec import (
    RecordedEmbeddingIdentity,
    _canonical_json,
    _exact_int,
    _exact_json_equal,
    _strict_json,
    manifest_line,
    read_gzip_embedding_identity,
    verify_bundle_identity,
)
from .errors import BundleError, ProtocolError
from .metadata import (
    ARRAY_LIMITS,
    STRING_LIMITS,
    MetadataError,
    normalize_package,
)
from .policy import (
    _BIDI_CONTROLS,
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
    INFERRED_CONDITION_ROWS,
    MAX_DOCUMENT_LINE_BYTES,
    MAX_DOCUMENTS,
    SHA256_RE,
    bundle_recipe_version,
    inferred_region_text,
    valid_bundle_builder,
)
from .presentation import presentation_digest

MANIFEST_NAME = "bundle-manifest.json"
DOCUMENTS_NAME = "fess-documents.jsonl.gz"
RESOURCE_CONTEXT_NAME = "resource-context.v1.jsonl.gz"
ARTIFACT_NAMES = (
    "source.jsonl.gz",
    "corpus.v2.jsonl.gz",
    DOCUMENTS_NAME,
    RESOURCE_CONTEXT_NAME,
)

MAX_MANIFEST_BYTES = 64 * 1024
MAX_ARTIFACT_FILE_BYTES = 64 * 1024 * 1024
MAX_ARTIFACT_EXPANDED_BYTES = 128 * 1024 * 1024
MAX_DOCUMENT_EXPANDED_BYTES = 128 * 1024 * 1024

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

_DOCUMENT_FIELDS = frozenset(
    (
        "url",
        "title",
        "content",
        "important_content",
        "mimetype",
        "filetype",
        "lang",
        "dataset_id",
        "name",
        "notes",
        "organization_id",
        "organization_name",
        "organization_title",
        "tags",
        "groups",
        "resource_formats",
        "license_id",
        "license_title",
        "metadata_created",
        "metadata_modified",
        "resource_count",
        "resource_context",
        "label",
        "role",
        "boost",
        "virtual_host",
    )
)

CATALOG_MANIFEST_POLICY = {
    "input": {
        "compressed_bytes_max": 64 * 1024 * 1024,
        "expanded_bytes_max": 128 * 1024 * 1024,
        "line_bytes_max": 1024 * 1024,
        "rows_min": 1,
        "rows_max": 10_000,
        "json_nesting_max": 32,
        "resources_per_dataset_max": 256,
        "regular_file": True,
        "no_symlink": True,
        "link_count": 1,
        "owner": "effective_uid",
        "strict_utf8": True,
        "strict_json": True,
    },
    "selection": {"private": False, "state": "active", "type": "dataset"},
    "output": {
        "artifact_compressed_bytes_max": 64 * 1024 * 1024,
        "artifact_expanded_bytes_max": 128 * 1024 * 1024,
        "artifact_line_bytes_max": 2 * 1024 * 1024,
        "artifact_records_min": 1,
        "artifact_records_max": 10_000,
        "gzip_mtime": 0,
        "file_mode": "0400",
        "directory_mode": "0500",
    },
    "normalization": {
        "unicode": "NFKC",
        "html": "text-only; script/style/noscript removed",
        "controls": "Unicode Cc/Cf removed",
        "string_character_limits": STRING_LIMITS,
        "array_item_limits": ARRAY_LIMITS,
    },
    "fess": {
        "field_allowlist": sorted(_DOCUMENT_FIELDS),
        "fixed_label": CATALOG_LABEL,
        "role": [CATALOG_SEARCH_ROLE],
        "boost": 1.0,
        "virtual_host": [CATALOG_VIRTUAL_HOST],
        "resource_download_url_field_included": False,
        "resource_landing_url_field_included": True,
        "email_addresses": False,
        "raw_spatial": False,
    },
    "resource_context": {
        "resources_per_dataset_max": resource_contract.MAX_RESOURCES,
        "columns_per_resource_max": resource_contract.MAX_COLUMNS,
        "column_characters_max": resource_contract.MAX_COLUMN_CHARS,
        "column_total_characters_max": (
            resource_contract.MAX_COLUMN_TOTAL_CHARS
        ),
        "excerpt_characters_max": resource_contract.MAX_EXCERPT_CHARS,
        "index_text_characters_max": resource_contract.MAX_INDEX_TEXT_CHARS,
    },
    "dataset_id_digest_encoding": (
        "lowercase UUIDs sorted, one UTF-8 ID plus LF per record"
    ),
}


# Catalogs before version 3 have this field. Nothing reads it.
_OLD_FIELDS = {"derived_coverage"}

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


_CORPUS_KEYS = frozenset(
    {
        "schema_version",
        "dataset_id",
        "name",
        "url",
        "title",
        "notes",
        "remarks",
        "process_step",
        "author",
        "maintainer",
        "organization",
        "tags",
        "groups",
        "keywords",
        "language",
        "data_type",
        "license_id",
        "license_title",
        "temporal",
        "bbox",
        "resources",
        "resource_count",
        "resource_formats",
        "metadata_created",
        "metadata_modified",
        "visibility",
        "state",
        "dataset_type",
    }
)


def _open_sealed(path: Path, *, max_bytes: int) -> tuple[int, os.stat_result]:
    try:
        by_name = path.lstat()
    except OSError:
        raise BundleError("cannot inspect a sealed bundle file") from None
    if stat.S_ISLNK(by_name.st_mode):
        raise BundleError("sealed bundle files must not be symlinks")
    try:
        descriptor = os.open(
            str(path),
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0),
        )
    except OSError:
        raise BundleError("cannot open a sealed bundle file") from None
    try:
        metadata = os.fstat(descriptor)
        if (
            not is_private_file(metadata, (0o400, 0o600))
            or metadata.st_size < 1
            or metadata.st_size > max_bytes
            or identity(metadata) != identity(by_name)
        ):
            raise BundleError("sealed bundle file metadata is unsafe")
    except Exception:
        os.close(descriptor)
        raise
    else:
        return descriptor, metadata


def _assert_unchanged(
    path: Path, descriptor: int, initial: os.stat_result
) -> None:
    try:
        if unchanged(initial, descriptor, path):
            return
    except OSError:
        pass
    raise BundleError("sealed bundle file changed while reading")


def _secure_read(path: Path, *, max_bytes: int) -> bytes:
    descriptor, metadata = _open_sealed(path, max_bytes=max_bytes)
    try:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(
                descriptor, min(1024 * 1024, max_bytes + 1 - total)
            )
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise BundleError("sealed bundle file exceeded its byte cap")
        if total != metadata.st_size:
            raise BundleError("sealed bundle file size changed while reading")
        _assert_unchanged(path, descriptor, metadata)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _verify_sealed_digest(
    descriptor: int, *, expected_sha256: str, expected_bytes: int
) -> None:
    digest = hashlib.sha256()
    total_compressed = 0
    while True:
        chunk = os.read(descriptor, 1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
        total_compressed += len(chunk)
    if (
        total_compressed != expected_bytes
        or digest.hexdigest() != expected_sha256
    ):
        raise BundleError("sealed artifact digest differs from its manifest")


def _gzip_line_exceeds_bounds(
    line: bytes, expanded: int, records: int, max_expanded_bytes: int
) -> bool:
    return (
        len(line) > MAX_DOCUMENT_LINE_BYTES
        or expanded > max_expanded_bytes
        or records > MAX_DOCUMENTS
        or not line.endswith(b"\n")
        or line == b"\n"
        or b"\r" in line
    )


def _read_gzip_lines(
    descriptor: int, *, max_expanded_bytes: int, collect: bool
) -> tuple[list[bytes], int, int]:
    os.lseek(descriptor, 0, os.SEEK_SET)
    duplicate = os.dup(descriptor)
    lines: list[bytes] = []
    expanded = 0
    records = 0
    try:
        with os.fdopen(duplicate, "rb", closefd=True) as raw:
            duplicate = -1
            with gzip.GzipFile(fileobj=raw, mode="rb") as stream:
                while True:
                    line = stream.readline(MAX_DOCUMENT_LINE_BYTES + 1)
                    if not line:
                        break
                    expanded += len(line)
                    records += 1
                    if _gzip_line_exceeds_bounds(
                        line, expanded, records, max_expanded_bytes
                    ):
                        raise BundleError(
                            "sealed gzip JSON Lines exceeds its bounds"
                        )
                    if collect:
                        lines.append(line[:-1])
    except (gzip.BadGzipFile, EOFError, OSError):
        raise BundleError(
            "sealed artifact is not a valid bounded gzip stream"
        ) from None
    finally:
        if duplicate >= 0:
            os.close(duplicate)
    return lines, expanded, records


def _secure_gzip_lines(
    path: Path,
    *,
    expected_sha256: str,
    expected_bytes: int,
    expected_expanded_bytes: int,
    expected_records: int,
    max_expanded_bytes: int,
    collect: bool,
) -> tuple[list[bytes], Optional[RecordedEmbeddingIdentity]]:
    descriptor, metadata = _open_sealed(
        path, max_bytes=MAX_ARTIFACT_FILE_BYTES
    )
    try:
        if metadata.st_size != expected_bytes:
            raise BundleError(
                "sealed artifact compressed size differs from its manifest"
            )
        _verify_sealed_digest(
            descriptor,
            expected_sha256=expected_sha256,
            expected_bytes=expected_bytes,
        )
        lines, expanded, records = _read_gzip_lines(
            descriptor,
            max_expanded_bytes=max_expanded_bytes,
            collect=collect,
        )
        if expanded != expected_expanded_bytes or records != expected_records:
            raise BundleError(
                "sealed artifact expanded size or record count "
                "differs from its manifest"
            )
        embedding_identity = (
            read_gzip_embedding_identity(descriptor)
            if path.name == ARTIFACT_NAMES[0]
            else None
        )
        _assert_unchanged(path, descriptor, metadata)
        return lines, embedding_identity
    finally:
        os.close(descriptor)


def _safe_text(value: Any, maximum: int) -> str:
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise BundleError("catalog document text field is invalid")
    if unicodedata.normalize("NFKC", value) != value:
        raise BundleError("catalog document text is not NFKC-normalized")
    if any(character in _BIDI_CONTROLS for character in value):
        raise BundleError("catalog document contains a bidi control")
    if any(
        unicodedata.category(character) in ("Cc", "Cf") for character in value
    ):
        raise BundleError("catalog document contains a control character")
    return value


def _safe_string_list(
    value: Any, *, maximum_items: int = 256, maximum_chars: int = 1024
) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum_items:
        raise BundleError("catalog document array field is invalid")
    result = [_safe_text(item, maximum_chars) for item in value]
    if len(result) != len(set(result)):
        raise BundleError("catalog document array contains duplicates")
    return result


def _validated_document(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _DOCUMENT_FIELDS:
        raise BundleError(
            "catalog document does not match its exact field allowlist"
        )
    dataset_id = value.get("dataset_id")
    if (
        not isinstance(dataset_id, str)
        or CKAN_UUID.fullmatch(dataset_id) is None
    ):
        raise BundleError("catalog dataset identifier is malformed")
    result = dict(value)
    result["name"] = _safe_text(result["name"], 256)
    if not resource_contract.is_dataset_url(result["url"], result["name"]):
        raise BundleError(
            "catalog document URL is outside the site of the catalog"
        )
    for field, maximum in (
        ("title", 512),
        ("notes", 32_768),
        ("important_content", 16_384),
        ("content", 50_000),
        ("mimetype", 256),
        ("filetype", 128),
        ("organization_id", 512),
        ("organization_name", 512),
        ("organization_title", 512),
        ("license_id", 512),
        ("license_title", 512),
        ("metadata_created", 128),
        ("metadata_modified", 128),
    ):
        result[field] = _safe_text(result[field], maximum)
    for field, maximum_items in (
        ("tags", 128),
        ("groups", 64),
        ("resource_formats", 256),
    ):
        result[field] = _safe_string_list(
            result[field], maximum_items=maximum_items
        )
    if not _exact_int(result.get("resource_count"), maximum=100_000):
        raise BundleError("catalog resource count is invalid")
    try:
        result["resource_context"] = (
            resource_contract.validate_resource_context(
                result["resource_context"]
            )
        )
    except ValueError as exc:
        raise BundleError(
            "catalog resource context is invalid: %s" % exc
        ) from exc
    if (
        result.get("label") != [CATALOG_LABEL]
        or result.get("lang") != ["auto"]
        or result.get("role") != [CATALOG_SEARCH_ROLE]
        or result.get("boost") != 1.0
        or type(result.get("boost")) is not float
        or result.get("virtual_host") != [CATALOG_VIRTUAL_HOST]
        or result.get("mimetype") != "text/plain"
        or result.get("filetype") != "txt"
    ):
        raise BundleError("catalog document fixed Fess fields are invalid")
    return result


def _assert_sealed_directory(directory: Path) -> None:
    try:
        root = directory.lstat()
        names = set(os.listdir(str(directory)))
    except OSError:
        raise BundleError(
            "cannot inspect the catalog bundle directory"
        ) from None
    if not is_private_directory(root, 0o500) or names != set(
        ARTIFACT_NAMES + (MANIFEST_NAME,)
    ):
        raise BundleError("catalog bundle directory is not sealed")


def _read_manifest(
    directory: Path, expected_manifest_sha256: str
) -> Mapping[str, Any]:
    manifest_raw = _secure_read(
        directory / MANIFEST_NAME,
        max_bytes=MAX_MANIFEST_BYTES,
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
        and set(artifacts) == set(ARTIFACT_NAMES)
        and _exact_int(
            manifest.get("dataset_count"), minimum=1, maximum=MAX_DOCUMENTS
        )
        and _exact_int(
            manifest.get("resource_count"), maximum=MAX_DOCUMENTS * 256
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


def _extent_totals_valid(counters, count):
    totals = [
        counters.get("extent_" + key, 0)
        for key in (
            *("geometry", "inferred_region", "unknown", "bbox_derived"),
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
        and _exact_json_equal(manifest.get("policy"), CATALOG_MANIFEST_POLICY)
        and _manifest_counters_valid(manifest)
    ):
        raise BundleError("catalog bundle manifest values are invalid")


_ARTIFACT_SCHEMA_VERSIONS = {
    "source.jsonl.gz": 1,
    "corpus.v2.jsonl.gz": 2,
    DOCUMENTS_NAME: 1,
    RESOURCE_CONTEXT_NAME: 1,
}


def _artifact_expanded_limit(name: str) -> int:
    if name == DOCUMENTS_NAME:
        return MAX_DOCUMENT_EXPANDED_BYTES
    return MAX_ARTIFACT_EXPANDED_BYTES


def _validate_artifact_descriptor(
    name: str, descriptor: Any, dataset_count: Any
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
            maximum=MAX_ARTIFACT_FILE_BYTES,
        )
        or not _exact_int(
            descriptor.get("expanded_bytes"),
            minimum=2,
            maximum=_artifact_expanded_limit(name),
        )
        or not _exact_int(
            descriptor.get("records"), minimum=1, maximum=MAX_DOCUMENTS
        )
        or descriptor["records"] != dataset_count
        or not _exact_int(
            descriptor.get("schema_version"),
            minimum=_ARTIFACT_SCHEMA_VERSIONS[name],
            maximum=_ARTIFACT_SCHEMA_VERSIONS[name],
        )
        or descriptor.get("media_type") != "application/x-ndjson+gzip"
    ):
        raise BundleError("catalog artifact descriptor values are invalid")


def _load_artifact_lines(
    directory: Path, manifest: Mapping[str, Any]
) -> tuple[dict[str, list[bytes]], Optional[RecordedEmbeddingIdentity]]:
    artifacts = manifest["artifacts"]
    artifact_lines: dict[str, list[bytes]] = {}
    embedding_identity = None
    for name in ARTIFACT_NAMES:
        descriptor = artifacts.get(name)
        _validate_artifact_descriptor(
            name, descriptor, manifest["dataset_count"]
        )
        artifact_lines[name], recorded = _secure_gzip_lines(
            directory / name,
            expected_sha256=descriptor["sha256"],
            expected_bytes=descriptor["bytes"],
            expected_expanded_bytes=descriptor["expanded_bytes"],
            expected_records=descriptor["records"],
            max_expanded_bytes=_artifact_expanded_limit(name),
            collect=True,
        )
        if recorded is not None:
            embedding_identity = recorded
    return artifact_lines, embedding_identity


def _parse_row(
    source_line: bytes,
    corpus_line: bytes,
    document_line: bytes,
    context_line: bytes,
) -> tuple[Any, Any, dict[str, Any], Any]:
    try:
        source = _strict_json(source_line)
        corpus = _strict_json(corpus_line)
        document = _validated_document(_strict_json(document_line))
        context_row = _strict_json(context_line)
    except ProtocolError:
        raise BundleError("catalog artifact JSON is malformed") from None
    return source, corpus, document, context_row


def _validate_source_and_corpus(
    source: Any, corpus: Any
) -> tuple[str, list[Mapping[str, Any]]]:
    source_id = source.get("id") if isinstance(source, Mapping) else None
    if (
        not isinstance(source_id, str)
        or CKAN_UUID.fullmatch(source_id.casefold()) is None
        or source.get("private") is not False
        or source.get("state") != "active"
        or source.get("type") != "dataset"
    ):
        raise BundleError("catalog source record is invalid")
    if (
        not isinstance(corpus, Mapping)
        or set(corpus)
        - {"extent", "spatial_issues", *(step.field for step in steps.STEPS)}
        - _OLD_FIELDS
        != _CORPUS_KEYS
        or not _exact_int(corpus.get("schema_version"), minimum=2, maximum=2)
        or corpus.get("visibility") != "public"
        or corpus.get("state") != "active"
        or corpus.get("dataset_type") != "dataset"
        or not isinstance(corpus.get("resources"), list)
        or len(corpus["resources"]) > 256
        or not _exact_int(corpus.get("resource_count"), maximum=256)
        or corpus["resource_count"] != len(corpus["resources"])
    ):
        raise BundleError("catalog corpus record is invalid")
    source_resources = source.get("resources")
    if source_resources is None:
        source_resources = []
    if (
        not isinstance(source_resources, list)
        or not all(isinstance(entry, Mapping) for entry in source_resources)
        or len(source_resources) != corpus["resource_count"]
    ):
        raise BundleError("catalog source and corpus resource counts disagree")
    return source_id, source_resources


def _validate_dataset_identity(
    source_id: str, corpus: Mapping[str, Any], document: Mapping[str, Any]
) -> None:
    if (
        source_id.casefold() != document["dataset_id"]
        or corpus.get("dataset_id") != document["dataset_id"]
        or corpus.get("name") != document["name"]
        or corpus.get("url") != document["url"]
        or corpus.get("resource_count") != document["resource_count"]
    ):
        raise BundleError("catalog artifacts disagree on dataset identity")


def _validated_enrichment(
    context_row: Any, document: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if (
        not isinstance(context_row, Mapping)
        or set(context_row) != {"schema_version", "dataset_id", "resources"}
        or not _exact_int(
            context_row.get("schema_version"), minimum=1, maximum=1
        )
        or context_row.get("dataset_id") != document["dataset_id"]
    ):
        raise BundleError("catalog resource context row is invalid")
    try:
        enrichment = resource_contract.validate_enrichment_resources(
            context_row["resources"]
        )
    except ValueError as exc:
        raise BundleError(
            "catalog resource enrichment is invalid: %s" % exc
        ) from exc
    contexts = [entry["context"] for entry in enrichment]
    if not _exact_json_equal(contexts, document["resource_context"]):
        raise BundleError("catalog document and resource context disagree")
    return enrichment, contexts


def _validate_context_resources(
    url: str,
    contexts: list[dict[str, Any]],
    corpus: Mapping[str, Any],
    source_resources: list[Mapping[str, Any]],
) -> None:
    resources_by_id = {
        resource.get("id"): resource
        for resource in corpus["resources"]
        if isinstance(resource, Mapping)
        and isinstance(resource.get("id"), str)
    }
    source_resource_ids = {
        resource["id"]
        for resource in source_resources
        if isinstance(resource.get("id"), str)
    }
    for context in contexts:
        resource = resources_by_id.get(context["resource_id"])
        if (
            resource is None
            or context["resource_id"] not in source_resource_ids
            or not isinstance(resource.get("format"), str)
            or resource["format"].upper() != context["format"]
            or context["url"]
            != resource_contract.resource_url(url, context["resource_id"])
        ):
            raise BundleError(
                "catalog enrichment does not match its dataset resource"
            )


def _validate_region_projection(corpus, document):
    if "inferred_regions" not in corpus:
        return
    prefix = inferred_region_text(corpus["inferred_regions"])
    for field in ("important_content", "content"):
        if document[field] != prefix and not document[field].startswith(
            prefix + " "
        ):
            raise BundleError("catalog indexed content omits inferred regions")


def _validate_extent(source, corpus, verify_membership):
    """Check what the publisher says about the location, and return it."""
    if "extent" not in corpus and "spatial_issues" not in corpus:
        return None
    extent = corpus.get("extent")
    # Only retained publisher geometry can reuse authenticated memberships.
    try:
        codes = (
            spatial.checked_codes(extent.get("codes"))
            if not verify_membership
            and isinstance(extent, dict)
            and extent.get("provenance") == "geometry"
            else None
        )
        if "spatial_issues" in corpus:
            expected, issues = spatial.catalog_extent(
                source, shape_codes=codes
            )
            # Without a shape or a box, the steps say what belongs here.
            if _exact_json_equal(corpus["spatial_issues"], issues) and (
                expected == spatial.UNKNOWN
                or _exact_json_equal(extent, expected)
            ):
                return expected, issues
        else:
            expected, _ = spatial.dataset_extent(
                source.get("spatial"),
                corpus.get("inferred_regions", ()),
                publisher_codes=codes,
            )
            if _exact_json_equal(extent, expected):
                return None
    except (KeyError, TypeError, ValueError):
        pass
    raise BundleError("catalog extent disagrees with the sealed source")


def _validate_steps(source, corpus, files, verified, recipe_version):
    """Run the steps again on the source, and compare what they add."""
    # A catalog without a version may be older than the steps. The oldest have
    # another rule for the extent, which _validate_extent() has checked.
    fields = [
        step.field
        for step in steps.STEPS
        if step.since <= (recipe_version or 0)
        or (step.field in corpus and (verified or step.field != "extent"))
    ]
    if not fields:
        return
    try:
        _, _, expected = normalize_package(
            source,
            {},
            shape_codes=(),
            verified_spatial=verified,
            files=files,
            recipe_version=recipe_version or steps.version_shown(corpus),
        )
    except MetadataError as exc:
        raise BundleError("sealed source metadata is invalid") from exc
    for field in fields:
        if (field in corpus) != (field in expected) or not _exact_json_equal(
            corpus.get(field), expected.get(field)
        ):
            raise BundleError(
                field.replace("_", " ") + " disagrees with source"
            )


def _bound_row(
    source_line: bytes,
    corpus_line: bytes,
    document_line: bytes,
    context_line: bytes,
    *,
    verify_membership: bool,
    recipe_version: Optional[int],
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]],
    Mapping[str, Any],
    Mapping[str, Any],
    str,
]:
    source, corpus, document, context_row = _parse_row(
        source_line, corpus_line, document_line, context_line
    )
    source_id, source_resources = _validate_source_and_corpus(source, corpus)
    _validate_dataset_identity(source_id, corpus, document)
    enrichment, contexts = _validated_enrichment(context_row, document)
    files = [entry["index_text"] for entry in enrichment]
    verified_spatial = _validate_extent(source, corpus, verify_membership)
    _validate_steps(source, corpus, files, verified_spatial, recipe_version)
    _validate_region_projection(corpus, document)
    _validate_context_resources(
        document["url"], contexts, corpus, source_resources
    )
    if any(text not in document["content"] for text in files):
        raise BundleError("catalog indexed content omits resource enrichment")
    digest = presentation_digest(corpus, source, enrichment)
    return document, contexts, corpus, source, digest


def _frozen_document(
    document: Mapping[str, Any],
    contexts: list[dict[str, Any]],
    bundle_id: str,
) -> Mapping[str, Any]:
    document_sha256 = hashlib.sha256(_canonical_json(document)).hexdigest()
    outbound = dict(document)
    outbound["depositar_bundle_id"] = bundle_id
    outbound["depositar_document_sha256"] = document_sha256
    outbound["resource_context"] = tuple(
        MappingProxyType({**context, "columns": tuple(context["columns"])})
        for context in contexts
    )
    return MappingProxyType(
        {
            key: tuple(value) if isinstance(value, list) else value
            for key, value in outbound.items()
        }
    )


def _resource_evidence(
    corpus: Mapping[str, Any], contexts: list[dict[str, Any]]
) -> tuple[Mapping[str, Any], ...]:
    """Derive each resource's per-source format evidence from sealed data.

    Content evidence comes only from a validated resource profile: the
    pinned extractor read that resource's bytes as CSV or PDF.
    """
    profiled = {
        context["resource_id"]: context["format"] for context in contexts
    }
    evidence = []
    for resource in corpus["resources"]:
        if not isinstance(resource, Mapping):
            raise BundleError("condition metadata shape is invalid")
        try:
            value = format_contract.format_evidence(
                resource, profiled.get(resource.get("id"))
            )
        except ValueError:
            raise BundleError("condition metadata shape is invalid") from None
        if value["extensions"] is not None:
            value["extensions"] = tuple(value["extensions"])
        evidence.append(MappingProxyType(value))
    return tuple(evidence)


def _choice_labels(corpus, document, source, choice):
    name = choice.source.rpartition(".")[2]
    if name in ARRAY_LIMITS:
        values = _safe_string_list(
            corpus[name],
            maximum_items=ARRAY_LIMITS[name],
            maximum_chars=STRING_LIMITS["list_item"],
        )
        if not all(values):
            raise BundleError("empty catalog condition label")
    else:
        # The document has a checked copy of a single text.
        values = [document[choice.source.replace(".", "_")]]
    clean = choice.declared_labels(source)
    groups = choice.declared_groups(source)
    return (*(value for value in values if value in clean), *groups)


def _condition_entry(
    corpus: Mapping[str, Any],
    contexts: list[dict[str, Any]],
    document: Mapping[str, Any],
    source: Mapping[str, Any],
) -> Mapping[str, Any]:
    if not isinstance(corpus.get("temporal"), dict) or not isinstance(
        corpus.get("bbox"), dict
    ):
        raise BundleError("condition metadata shape is invalid")
    return MappingProxyType(
        {
            "temporal": MappingProxyType(dict(corpus["temporal"])),
            "title": corpus["title"],
            "bbox": MappingProxyType(dict(corpus["bbox"])),
            **(
                {"extent": spatial.freeze_extent(corpus["extent"])}
                if "extent" in corpus
                else {}
            ),
            "spatial_issues": tuple(corpus.get("spatial_issues", ())),
            **{
                step.field: spatial.freeze_extent(corpus[step.field])
                for step in steps.STEPS
                if step.field in corpus
            },
            "resource_formats": tuple(corpus["resource_formats"]),
            **{
                choice.name: _choice_labels(corpus, document, source, choice)
                for choice in CKAN_CHOICES
            },
            # Validates each resource as a mapping before names are read.
            "resource_evidence": _resource_evidence(corpus, contexts),
            "resource_names": tuple(
                (name, fmt)
                for resource in corpus["resources"]
                if "@" not in (name := resource["name"])
                and "@" not in (fmt := resource["format"])
            ),
            "dated_versions": coverage.dated_versions(
                corpus["url"], corpus["resources"]
            ),
            "file_years": coverage.file_years(
                [resource.get("name") for resource in corpus["resources"]],
                corpus.get("metadata_modified"),
            ),
            "title_coverage": coverage.title_coverage(
                corpus.get("title"), corpus.get("metadata_modified")
            ),
        }
    )


def _load_documents(
    artifact_lines: Mapping[str, list[bytes]],
    manifest: Mapping[str, Any],
    *,
    verify_membership: bool,
    recipe_version: Optional[int],
) -> tuple[
    tuple[Mapping[str, Any], ...],
    dict[str, Mapping[str, Any]],
    dict[str, Mapping[str, Any]],
    dict[str, str],
]:
    documents: list[Mapping[str, Any]] = []
    by_url: dict[str, Mapping[str, Any]] = {}
    condition_metadata: dict[str, Mapping[str, Any]] = {}
    presentation = {}
    dataset_ids = set()
    dataset_id_digest = hashlib.sha256()
    summed_resource_count = 0
    for row_lines in zip(
        artifact_lines["source.jsonl.gz"],
        artifact_lines["corpus.v2.jsonl.gz"],
        artifact_lines[DOCUMENTS_NAME],
        artifact_lines[RESOURCE_CONTEXT_NAME],
    ):
        document, contexts, corpus, source, digest = _bound_row(
            *row_lines,
            verify_membership=verify_membership,
            recipe_version=recipe_version,
        )
        url = document["url"]
        dataset_id = document["dataset_id"]
        presentation[dataset_id] = digest
        if url in by_url or dataset_id in dataset_ids:
            raise BundleError("catalog bundle contains duplicate datasets")
        frozen = _frozen_document(document, contexts, manifest["bundle_id"])
        documents.append(frozen)
        by_url[url] = frozen
        condition_metadata[dataset_id] = _condition_entry(
            corpus, contexts, document, source
        )
        dataset_ids.add(dataset_id)
        summed_resource_count += document["resource_count"]
        dataset_id_digest.update(dataset_id.encode("ascii") + b"\n")
    if dataset_id_digest.hexdigest() != manifest["dataset_ids_sha256"]:
        raise BundleError("catalog dataset identity digest is invalid")
    if summed_resource_count != manifest["resource_count"]:
        raise BundleError("catalog resource count differs from its manifest")
    _validate_extent_totals(condition_metadata, manifest)
    return tuple(documents), by_url, condition_metadata, presentation


def _validate_extent_totals(documents, manifest):
    counts = {}
    for row in documents.values():
        if extent := row.get("extent"):
            kind = "extent_" + extent["provenance"]
            counts[kind] = counts.get(kind, 0) + 1
    expected = {
        key: count
        for key, count in manifest["normalization_counters"].items()
        if key.startswith("extent_")
        and key != "extent_invalid_geometry"
        and count
    }
    if counts != expected:
        raise BundleError("catalog extent counts differ from the manifest")


@dataclass(frozen=True)
class CatalogBundle:
    bundle_id: str
    manifest_sha256: str
    documents: tuple[Mapping[str, Any], ...]
    by_url: Mapping[str, Mapping[str, Any]]
    condition_metadata: Mapping[str, Mapping[str, Any]]
    recipe_version: Optional[int] = None
    embedding_identity: Optional[RecordedEmbeddingIdentity] = None
    source_records_sha256: str = ""
    presentation: Mapping[str, str] = data_field(default_factory=dict)

    @cached_property
    def ids_by_choice(self) -> dict[str, dict[tuple[str, ...], list[str]]]:
        """The dataset IDs for each set of values that a choice reads."""
        return group_by_values(self.condition_metadata)

    @cached_property
    def condition_values(self) -> Mapping[str, frozenset[str]]:
        """Exact labels drawn from the same verified records as projection."""
        groups = self.ids_by_choice.items()
        return MappingProxyType(
            {name: frozenset().union(*values) for name, values in groups}
        )

    @property
    def expected_inventory_entries(self) -> tuple[tuple[str, str, str], ...]:
        """Return the exact immutable identity expected in the active index."""

        return tuple(
            (
                url,
                self.bundle_id,
                document["depositar_document_sha256"],
            )
            for url, document in sorted(self.by_url.items())
        )

    @classmethod
    def load(
        cls,
        directory: Path,
        *,
        expected_manifest_sha256: str,
        verify_membership: bool = True,
        expected_recipe_version: Optional[int] = None,
    ) -> CatalogBundle:
        if SHA256_RE.fullmatch(expected_manifest_sha256 or "") is None:
            raise BundleError("expected manifest digest is malformed")
        directory = Path(directory)
        _assert_sealed_directory(directory)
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
        artifact_lines, embedding_identity = _load_artifact_lines(
            directory, manifest
        )
        documents, by_url, condition_metadata, presentation = _load_documents(
            artifact_lines,
            manifest,
            verify_membership=verify_membership,
            recipe_version=recipe_version,
        )
        source_digest = hashlib.sha256()
        for line in artifact_lines[ARTIFACT_NAMES[0]]:
            source_digest.update(line)
            source_digest.update(b"\n")
        return cls(
            bundle_id=manifest["bundle_id"],
            manifest_sha256=expected_manifest_sha256,
            documents=documents,
            by_url=MappingProxyType(by_url),
            condition_metadata=MappingProxyType(condition_metadata),
            presentation=MappingProxyType(presentation),
            recipe_version=recipe_version,
            embedding_identity=embedding_identity,
            source_records_sha256=source_digest.hexdigest(),
        )
