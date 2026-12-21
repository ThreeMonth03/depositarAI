"""Validate sealed metadata bundles and their file/content identities."""

from __future__ import annotations

import calendar
import gzip
import hashlib
import html
import os
import re
import stat
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
    Tuple,
)

from . import formats as format_contract
from . import resources as resource_contract
from . import spatial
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
    CATALOG_FIELDS,
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
    INFERRED_CONDITION_ROWS,
    MAX_DOCUMENTS,
    MAX_INFERRED_REGIONS,
    SHA256_RE,
    bundle_recipe_version,
    catalog_label,
    derived_coverage,
    effective_languages,
    inferred_region_text,
    valid_bundle_builder,
)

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


MAX_MANIFEST_LINES = 128


MAX_ARTIFACT_FILE_BYTES = 64 * 1024 * 1024


MAX_ARTIFACT_EXPANDED_BYTES = 128 * 1024 * 1024


MAX_DOCUMENT_EXPANDED_BYTES = 128 * 1024 * 1024


MAX_DOCUMENT_LINE_BYTES = 2 * 1024 * 1024


MAX_BULK_DOCUMENTS = 500


SAFE_FILE_MODES = frozenset((0o400, 0o600))


DATASET_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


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


def _stat_identity(value: os.stat_result) -> Tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_uid,
        value.st_nlink,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def _open_sealed(
    path: Path, *, expected_uid: int, max_bytes: int
) -> Tuple[int, os.stat_result]:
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
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or metadata.st_uid != expected_uid
            or stat.S_IMODE(metadata.st_mode) not in SAFE_FILE_MODES
            or metadata.st_size < 1
            or metadata.st_size > max_bytes
            or _stat_identity(metadata) != _stat_identity(by_name)
        ):
            raise BundleError("sealed bundle file metadata is unsafe")
        return descriptor, metadata
    except Exception:
        os.close(descriptor)
        raise


def _assert_unchanged(
    path: Path, descriptor: int, initial: os.stat_result
) -> None:
    try:
        by_descriptor = os.fstat(descriptor)
        by_name = path.lstat()
    except OSError:
        raise BundleError("sealed bundle file changed while reading") from None
    if _stat_identity(initial) != _stat_identity(
        by_descriptor
    ) or _stat_identity(initial) != _stat_identity(by_name):
        raise BundleError("sealed bundle file changed while reading")


def _secure_read(path: Path, *, expected_uid: int, max_bytes: int) -> bytes:
    descriptor, metadata = _open_sealed(
        path, expected_uid=expected_uid, max_bytes=max_bytes
    )
    try:
        chunks: List[bytes] = []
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
) -> Tuple[List[bytes], int, int]:
    os.lseek(descriptor, 0, os.SEEK_SET)
    duplicate = os.dup(descriptor)
    lines: List[bytes] = []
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
    expected_uid: int,
    expected_sha256: str,
    expected_bytes: int,
    expected_expanded_bytes: int,
    expected_records: int,
    max_expanded_bytes: int,
    collect: bool,
) -> tuple[list[bytes], Optional[RecordedEmbeddingIdentity]]:
    descriptor, metadata = _open_sealed(
        path, expected_uid=expected_uid, max_bytes=MAX_ARTIFACT_FILE_BYTES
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


def _validate_dataset_url(value: Any, slug: Any) -> str:
    if not isinstance(value, str) or not isinstance(slug, str):
        raise BundleError("catalog document URL or slug is malformed")
    slug = _safe_text(slug, "name", 256)
    if not slug:
        raise BundleError("catalog dataset slug is empty")
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        raise BundleError("catalog document URL is malformed") from None
    canonical_path = "/dataset/" + urllib.parse.quote(slug, safe="")
    if (
        parsed.scheme != "https"
        or parsed.netloc != "data.depositar.io"
        or parsed.hostname != "data.depositar.io"
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path != canonical_path
        or value != "https://data.depositar.io" + canonical_path
    ):
        raise BundleError(
            "catalog document URL is outside "
            "the canonical Depositar dataset origin"
        )
    return value


def _safe_text(value: Any, field: str, maximum: int) -> str:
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
) -> List[str]:
    if not isinstance(value, list) or len(value) > maximum_items:
        raise BundleError("catalog document array field is invalid")
    result = [_safe_text(item, "array", maximum_chars) for item in value]
    if len(result) != len(set(result)):
        raise BundleError("catalog document array contains duplicates")
    return result


def _validated_document(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _DOCUMENT_FIELDS:
        raise BundleError(
            "catalog document does not match its exact field allowlist"
        )
    dataset_id = value.get("dataset_id")
    if (
        not isinstance(dataset_id, str)
        or DATASET_ID_RE.fullmatch(dataset_id) is None
    ):
        raise BundleError("catalog dataset identifier is malformed")
    result = dict(value)
    result["name"] = _safe_text(result["name"], "name", 256)
    result["url"] = _validate_dataset_url(result["url"], result["name"])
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
        result[field] = _safe_text(result[field], field, maximum)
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


def _operator_uid(operator_uid: Optional[int]) -> int:
    uid = os.geteuid() if operator_uid is None else operator_uid
    if not _exact_int(uid, minimum=0):
        raise BundleError("operator UID is invalid")
    return uid


def _assert_sealed_directory(directory: Path, uid: int) -> None:
    try:
        root = directory.lstat()
        names = set(os.listdir(str(directory)))
    except OSError:
        raise BundleError(
            "cannot inspect the catalog bundle directory"
        ) from None
    if (
        not stat.S_ISDIR(root.st_mode)
        or stat.S_ISLNK(root.st_mode)
        or root.st_uid != uid
        or stat.S_IMODE(root.st_mode) != 0o500
        or names != set(ARTIFACT_NAMES + (MANIFEST_NAME,))
    ):
        raise BundleError("catalog bundle directory is not sealed")


def _read_manifest(
    directory: Path, uid: int, expected_manifest_sha256: str
) -> Mapping[str, Any]:
    manifest_raw = _secure_read(
        directory / MANIFEST_NAME,
        expected_uid=uid,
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
        and set(counters).issubset(_NORMALIZATION_COUNTERS)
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
        for key in ("geometry", "inferred_region", "unknown", "bbox_derived")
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
    directory: Path, uid: int, manifest: Mapping[str, Any]
) -> tuple[dict[str, list[bytes]], Optional[RecordedEmbeddingIdentity]]:
    artifacts = manifest["artifacts"]
    artifact_lines: Dict[str, List[bytes]] = {}
    embedding_identity = None
    for name in ARTIFACT_NAMES:
        descriptor = artifacts.get(name)
        _validate_artifact_descriptor(
            name, descriptor, manifest["dataset_count"]
        )
        artifact_lines[name], recorded = _secure_gzip_lines(
            directory / name,
            expected_uid=uid,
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
) -> Tuple[Any, Any, Dict[str, Any], Any]:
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
) -> Tuple[str, List[Mapping[str, Any]]]:
    source_id = source.get("id") if isinstance(source, Mapping) else None
    if (
        not isinstance(source, Mapping)
        or not isinstance(source_id, str)
        or DATASET_ID_RE.fullmatch(source_id.casefold()) is None
        or source.get("private") is not False
        or source.get("state") != "active"
        or source.get("type") != "dataset"
        or not isinstance(corpus, Mapping)
        or set(corpus)
        - {
            "inferred_language",
            "inferred_county",
            "inferred_regions",
            "extent",
            "spatial_issues",
            "derived_coverage",
        }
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
        raise BundleError("catalog source or corpus semantics are invalid")
    source_resources = source.get("resources")
    if source_resources is None:
        source_resources = []
    if (
        not isinstance(source_resources, list)
        or len(source_resources) > 256
        or not all(
            isinstance(resource, Mapping) for resource in source_resources
        )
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
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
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
    contexts: List[Dict[str, Any]],
    corpus: Mapping[str, Any],
    source_resources: List[Mapping[str, Any]],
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


_INFERRED_REGION_FORMATS = {
    "place": re.compile(r"[㐀-鿿\U00020000-\U000323af]{2,40}"),
    "county": re.compile(r"[㐀-鿿]{2}[縣市]"),
    "town": re.compile(r"[㐀-鿿\U00020000-\U000323af]{1,5}[鄉鎮市區]"),
    "county_code": re.compile(r"[0-9]{5}"),
    "town_code": re.compile(r"[0-9]{8}"),
    "source": re.compile(r"title|notes"),
}


def _valid_region(region, corpus):
    return (
        isinstance(region, dict)
        and region.keys() == _INFERRED_REGION_FORMATS.keys()
        and all(
            isinstance(region[key], str) and pattern.fullmatch(region[key])
            for key, pattern in _INFERRED_REGION_FORMATS.items()
        )
        and isinstance(corpus.get(region["source"]), str)
        and region["place"] in corpus[region["source"]]
    )


def _validate_region_projection(corpus, document):
    if "inferred_regions" not in corpus:
        return
    regions = corpus["inferred_regions"]
    if (
        not isinstance(regions, list)
        or not 1 <= len(regions) <= MAX_INFERRED_REGIONS
        or not all(_valid_region(region, corpus) for region in regions)
    ):
        raise BundleError("inferred regions are invalid")
    codes = [region["town_code"] for region in regions]
    if (
        codes != sorted(set(codes))
        or len({(r["county_code"], r["county"], r["source"]) for r in regions})
        != 1
    ):
        raise BundleError("inferred regions disagree on scope")
    prefix = inferred_region_text(regions)
    for field in ("important_content", "content"):
        if document[field] != prefix and not document[field].startswith(
            prefix + " "
        ):
            raise BundleError("catalog indexed content omits inferred regions")


def _validate_extent(source, corpus, verify_membership):
    if "extent" not in corpus and "spatial_issues" not in corpus:
        return None
    extent = corpus.get("extent")
    regions = corpus.get("inferred_regions", ())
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
                source, regions, shape_codes=codes
            )
            if not _exact_json_equal(corpus["spatial_issues"], issues):
                raise ValueError("invalid catalog spatial issues")
        else:
            expected, _ = spatial.dataset_extent(
                source.get("spatial"), regions, publisher_codes=codes
            )
        if _exact_json_equal(extent, expected):
            return (expected, issues) if "spatial_issues" in corpus else None
    except ValueError:
        pass
    raise BundleError("catalog extent disagrees with the sealed source")


def _validate_inferred_conditions(source, corpus, verified, *, required):
    fields = ("inferred_county", "inferred_language")
    if not required and not any(field in corpus for field in fields):
        return
    try:
        _, _, expected = normalize_package(
            source, {}, shape_codes=(), verified_spatial=verified
        )
    except MetadataError as exc:
        raise BundleError("sealed source metadata is invalid") from exc
    for field in fields:
        if (required or field in corpus) and (
            corpus.get(field) != expected.get(field)
            or (field in corpus) != (field in expected)
        ):
            raise BundleError(
                field.replace("_", " ") + " disagrees with source"
            )
    if "inferred_county" in corpus and corpus.get("extent") != spatial.UNKNOWN:
        raise BundleError("inferred county disagrees with catalog metadata")


def _validate_derived_coverage(corpus):
    if "derived_coverage" not in corpus:
        return
    period = corpus["derived_coverage"]
    if not isinstance(period, dict) or not _exact_json_equal(
        period, derived_coverage(corpus)
    ):
        raise BundleError("catalog derived coverage disagrees with metadata")


def _bound_row(
    source_line: bytes,
    corpus_line: bytes,
    document_line: bytes,
    context_line: bytes,
    *,
    verify_membership: bool,
    require_inferred_conditions: bool,
) -> Tuple[
    Dict[str, Any], List[Dict[str, Any]], Mapping[str, Any], Mapping[str, Any]
]:
    source, corpus, document, context_row = _parse_row(
        source_line, corpus_line, document_line, context_line
    )
    source_id, source_resources = _validate_source_and_corpus(source, corpus)
    _validate_dataset_identity(source_id, corpus, document)
    _validate_region_projection(corpus, document)
    verified_spatial = _validate_extent(source, corpus, verify_membership)
    _validate_inferred_conditions(
        source, corpus, verified_spatial, required=require_inferred_conditions
    )
    _validate_derived_coverage(corpus)
    enrichment, contexts = _validated_enrichment(context_row, document)
    _validate_context_resources(
        document["url"], contexts, corpus, source_resources
    )
    if any(
        entry["index_text"] not in document["content"] for entry in enrichment
    ):
        raise BundleError("catalog indexed content omits resource enrichment")
    return document, contexts, corpus, source


def _frozen_document(
    document: Mapping[str, Any],
    contexts: List[Dict[str, Any]],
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


_VERSION_DATE = re.compile(
    r"(?:^|[-_ ])(?:v(?:ersion[-_ ])?|snapshot[-_ ]|release[-_ ])"
    r"(?P<year>[12][0-9]{3})(?P<sep>[-_]?)(?P<month>[0-9]{2})"
    r"(?P=sep)(?P<day>[0-9]{2})"
    r"(?:\.[a-z0-9]{1,8})?$",
    re.I,
)


def dated_versions(dataset_url, resources):
    """Project date-labelled versions from the sealed resource list."""
    versions = []
    for resource in resources:
        name = resource["name"]
        if not (match := _VERSION_DATE.search(name)):
            continue
        try:
            day = date(
                int(match["year"]), int(match["month"]), int(match["day"])
            )
            resource_contract._text(
                name, resource_contract.MAX_RESOURCE_NAME_CHARS, required=True
            )
            url = resource_contract.resource_url(
                dataset_url, resource["id"].lower()
            )
        except ValueError:
            continue
        versions.append((day, resource["format"].strip().upper(), name, url))
    return tuple(versions)


def _resource_evidence(
    corpus: Mapping[str, Any], contexts: List[Dict[str, Any]]
) -> Tuple[Mapping[str, Any], ...]:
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


FIRST_FILE_YEAR = 1950
# A year touching an ASCII letter or digit is more often a version
# (v2023a), a product (JPEG2000) or part of a longer number (20240320).
_FILE_YEAR = re.compile(r"(?<![0-9A-Za-z])[0-9]{4}(?![0-9A-Za-z])")
_YEAR_PREFIX = re.compile(r"[0-9]{4}(?![0-9])")


def file_years(names: List[Any], modified: Any) -> Tuple[int, ...]:
    """Return the distinct years that resource names show, ascending.

    A year counts from 1950 to the year after the dataset's last metadata
    change, so plans (2050) and lot numbers (2187) stay out. The years are
    separate time evidence and never replace the declared coverage: a file
    year may be a publication or report year.

    :param names: resource names from the sealed corpus.
    :param modified: the dataset's ``metadata_modified`` text; without a
        leading four-digit year no name year counts.
    :raises BundleError: when a name is not text.
    """
    if any(not isinstance(name, str) for name in names):
        raise BundleError("condition metadata shape is invalid")
    if not isinstance(modified, str) or not _YEAR_PREFIX.match(modified):
        return ()
    last = int(modified[:4]) + 1
    found = {int(year) for name in names for year in _FILE_YEAR.findall(name)}
    return tuple(sorted(y for y in found if FIRST_FILE_YEAR <= y <= last))


# Republic of China (民國) year N is Western year N + 1911.
ROC_OFFSET = 1911
_ROC_TO = r"[~\-〜–—至到]"
# Leftmost first: a range (108~109年度, 104-111年), a year with its month
# or day (114年5月, 110年1月14日), a fiscal year (111年度) or a bare year
# (113年-...). A number after a digit, letter, ".", "+" or "第" is a
# chainage (1K+450), a code or an ordinal, not a year.
_ROC_PERIOD = re.compile(
    r"(?<![0-9A-Za-z.+第])(?P<roc>民國\s*)?(?P<year>[0-9]{2,3})\s*(?:"
    r"(?:年度?\s*)?" + _ROC_TO + r"\s*(?:民國\s*)?(?P<until>[0-9]{2,3})\s*年"
    r"(?P<fiscal_until>度)?"
    r"|年\s*(?P<month>[0-9]{1,2})\s*月(?:\s*(?P<day>[0-9]{1,2})\s*日)?"
    r"(?P<months>\s*(?:[及和與、,]|" + _ROC_TO + r")\s*[0-9]{1,2}\s*月)?"
    r"|年(?P<fiscal>度)"
    r"|年(?P<bare>)"
    r")"
)
# A plain "年" followed by these counts years or names a decade or a
# semester: 100年來, 100年前, 120年歷史, 民國70年代, 108年下學期.
_NOT_A_YEAR = re.compile(
    r"\s*(?:[來来間间內内以多餘余之老]|代(?!表)|前(?!瞻)|後(?!續)|左右"
    r"|歷史|历史|紀念|纪念|[週周]年|[上下]?[學学]期)"
)


def _reading(match: re.Match, title: str) -> str:
    """Read one match as a "year", a "count" or "unclear".

    Two-digit numbers are years only with 民國, 年度 or a month. A bare
    three-digit number right after a CJK character may be a count
    (創校110年) or a year (107年與110年), so it is unclear.
    """
    plain = match["bare"] is not None or (
        match["until"] is not None and match["fiscal_until"] is None
    )
    if plain and _NOT_A_YEAR.match(title, match.end()):
        return "count"
    if match["roc"] or match["fiscal"] or match["fiscal_until"]:
        return "year"
    if match["month"] is not None:
        return "year"
    if len(match["year"]) != 3 or len(match["until"] or "000") != 3:
        return "count"
    if match["until"] is not None or match.start() == 0:
        return "year"
    before = title[match.start() - 1]
    if unicodedata.name(before, "").startswith("CJK "):
        return "unclear"
    return "year"


def _roc_period(match: re.Match, last: int) -> Tuple[date, date, str, str]:
    """Return one match's first and last days and endpoint texts.

    :raises ValueError: when a year lies outside 1950 to *last*, a range
        does not ascend, or a month or day does not exist.
    """
    first = int(match["year"]) + ROC_OFFSET
    until = int(match["until"] or match["year"]) + ROC_OFFSET
    if not FIRST_FILE_YEAR <= first <= until <= last or (
        match["until"] is not None and first == until
    ):
        raise ValueError("implausible ROC year")
    if match["month"] is None or match["months"]:
        return date(first, 1, 1), date(until, 12, 31), str(first), str(until)
    month = int(match["month"])
    if match["day"] is None:
        low = date(first, month, 1)
        high = date(first, month, calendar.monthrange(first, month)[1])
        return low, high, low.isoformat()[:7], low.isoformat()[:7]
    day = date(first, month, int(match["day"]))
    return day, day, day.isoformat(), day.isoformat()


def title_coverage(title: Any, modified: Any) -> Optional[Mapping[str, str]]:
    """Return the period a title names in ROC years, or None.

    Every year must lie from 1950 to the year after the last metadata
    change, the named years must be consecutive, no number may be unclear
    and any four-digit year in the title must fall among them; otherwise
    the title is ambiguous and names no period. Counts (100年來) are
    skipped. The start keeps the precision of its earliest period, the end
    that of its latest: 114年5月 is 2025-05 to 2025-05.

    :param title: the sealed corpus title, NFKC-normalized.
    :param modified: the dataset's ``metadata_modified`` text.
    :return: ``{"start", "end"}`` date texts or None.
    :raises BundleError: when the title is not text.
    """
    if not isinstance(title, str):
        raise BundleError("condition metadata shape is invalid")
    if not isinstance(modified, str) or not _YEAR_PREFIX.match(modified):
        return None
    last = int(modified[:4]) + 1
    readings = [(m, _reading(m, title)) for m in _ROC_PERIOD.finditer(title)]
    if any(reading == "unclear" for _, reading in readings):
        return None
    try:
        periods = [
            _roc_period(match, last)
            for match, reading in readings
            if reading == "year"
        ]
    except ValueError:
        return None
    years = {
        year
        for low, high, _, _ in periods
        for year in range(low.year, high.year + 1)
    }
    western = {int(year) for year in _FILE_YEAR.findall(title)}
    if not years or len(years) != max(years) - min(years) + 1:
        return None
    if any(
        FIRST_FILE_YEAR <= year <= last and year not in years
        for year in western
    ):
        return None
    # On equal days the coarser endpoint wins, so it never claims more.
    start = min(periods, key=lambda p: (p[0], -p[1].toordinal()))[2]
    end = max(periods, key=lambda p: (p[1], -p[0].toordinal()))[3]
    return MappingProxyType({"start": start, "end": end})


def _source_condition_labels(values):
    if not isinstance(values, (list, tuple)):
        return set()
    clean = set()
    for raw in values:
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", html.unescape(raw)).strip(" ")
        # Reject controls even when the corpus's prose cleanup removed them.
        label = " ".join(part for part in text.split(" ") if part)
        if catalog_label(label):
            clean.add(label)
    return clean


def _condition_labels(corpus, source, field):
    values = _safe_string_list(
        corpus[field],
        maximum_items=ARRAY_LIMITS[field],
        maximum_chars=STRING_LIMITS["list_item"],
    )
    if not all(values):
        raise BundleError("empty catalog condition label")
    clean = _source_condition_labels(source.get(field))
    return tuple(value for value in values if value in clean)


def _condition_publisher(source, publisher):
    organization = source.get("organization")
    title = (
        organization.get("title") if isinstance(organization, dict) else None
    )
    return (
        (publisher,) if publisher in _source_condition_labels((title,)) else ()
    )


def _condition_entry(
    corpus: Mapping[str, Any],
    contexts: List[Dict[str, Any]],
    publisher: str,
    source: Mapping[str, Any],
) -> Mapping[str, Any]:
    if not isinstance(corpus.get("temporal"), dict) or not isinstance(
        corpus.get("bbox"), dict
    ):
        raise BundleError("condition metadata shape is invalid")
    inferred = corpus.get("inferred_language")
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
            **(
                {"inferred_county": code}
                if (code := corpus.get("inferred_county"))
                else {}
            ),
            **(
                {
                    "derived_coverage": MappingProxyType(
                        corpus["derived_coverage"]
                    )
                }
                if "derived_coverage" in corpus
                else {}
            ),
            "resource_formats": tuple(corpus["resource_formats"]),
            "publisher": _condition_publisher(source, publisher),
            "data_type": _condition_labels(corpus, source, "data_type"),
            "language": _condition_labels(corpus, source, "language"),
            "inferred_language": inferred,
            # Validates each resource as a mapping before names are read.
            "resource_evidence": _resource_evidence(corpus, contexts),
            "resource_names": tuple(
                (name, fmt)
                for resource in corpus["resources"]
                if "@" not in (name := resource["name"])
                and "@" not in (fmt := resource["format"])
            ),
            "dated_versions": dated_versions(
                corpus["url"], corpus["resources"]
            ),
            "file_years": file_years(
                [resource.get("name") for resource in corpus["resources"]],
                corpus.get("metadata_modified"),
            ),
            "title_coverage": title_coverage(
                corpus.get("title"), corpus.get("metadata_modified")
            ),
        }
    )


def _load_documents(
    artifact_lines: Mapping[str, List[bytes]],
    manifest: Mapping[str, Any],
    *,
    verify_membership: bool,
) -> Tuple[
    Tuple[Mapping[str, Any], ...],
    Dict[str, Mapping[str, Any]],
    Dict[str, Mapping[str, Any]],
]:
    documents: List[Mapping[str, Any]] = []
    by_url: Dict[str, Mapping[str, Any]] = {}
    condition_metadata: Dict[str, Mapping[str, Any]] = {}
    dataset_ids = set()
    dataset_id_digest = hashlib.sha256()
    summed_resource_count = 0
    # Earlier bundles may predate these derivations. Check every stored label
    # and also require completeness for bundles built with this recipe.
    require_inferred_conditions = (
        INFERRED_CONDITION_ROWS in manifest["normalization_counters"]
    )
    for row_lines in zip(
        artifact_lines["source.jsonl.gz"],
        artifact_lines["corpus.v2.jsonl.gz"],
        artifact_lines[DOCUMENTS_NAME],
        artifact_lines[RESOURCE_CONTEXT_NAME],
    ):
        document, contexts, corpus, source = _bound_row(
            *row_lines,
            verify_membership=verify_membership,
            require_inferred_conditions=require_inferred_conditions,
        )
        url = document["url"]
        dataset_id = document["dataset_id"]
        if url in by_url or dataset_id in dataset_ids:
            raise BundleError("catalog bundle contains duplicate datasets")
        frozen = _frozen_document(document, contexts, manifest["bundle_id"])
        documents.append(frozen)
        by_url[url] = frozen
        condition_metadata[dataset_id] = _condition_entry(
            corpus, contexts, document["organization_title"], source
        )
        dataset_ids.add(dataset_id)
        summed_resource_count += document["resource_count"]
        dataset_id_digest.update(dataset_id.encode("ascii") + b"\n")
    if dataset_id_digest.hexdigest() != manifest["dataset_ids_sha256"]:
        raise BundleError("catalog dataset identity digest is invalid")
    if summed_resource_count != manifest["resource_count"]:
        raise BundleError("catalog resource count differs from its manifest")
    _validate_extent_totals(condition_metadata, manifest)
    return tuple(documents), by_url, condition_metadata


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
    documents_sha256: str
    documents: Tuple[Mapping[str, Any], ...]
    by_url: Mapping[str, Mapping[str, Any]]
    condition_metadata: Mapping[str, Mapping[str, Any]]
    recipe_version: Optional[int] = None
    embedding_identity: Optional[RecordedEmbeddingIdentity] = None
    source_records_sha256: str = ""

    @cached_property
    def condition_values(self) -> Mapping[str, frozenset[str]]:
        """Exact labels drawn from the same verified records as projection."""
        return MappingProxyType(
            {
                field: frozenset(
                    value
                    for row in self.condition_metadata.values()
                    for value in (
                        effective_languages(row)
                        if field == "language"
                        else row.get(field, ())
                    )
                )
                for field in CATALOG_FIELDS
            }
        )

    @property
    def expected_inventory_entries(self) -> Tuple[Tuple[str, str, str], ...]:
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
        operator_uid: Optional[int] = None,
        verify_membership: bool = True,
        expected_recipe_version: Optional[int] = None,
    ) -> "CatalogBundle":
        if SHA256_RE.fullmatch(expected_manifest_sha256 or "") is None:
            raise BundleError("expected manifest digest is malformed")
        uid = _operator_uid(operator_uid)
        directory = Path(directory)
        _assert_sealed_directory(directory, uid)
        manifest = _read_manifest(directory, uid, expected_manifest_sha256)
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
            directory, uid, manifest
        )
        documents, by_url, condition_metadata = _load_documents(
            artifact_lines, manifest, verify_membership=verify_membership
        )
        source_digest = hashlib.sha256()
        for line in artifact_lines[ARTIFACT_NAMES[0]]:
            source_digest.update(line)
            source_digest.update(b"\n")
        return cls(
            bundle_id=manifest["bundle_id"],
            manifest_sha256=expected_manifest_sha256,
            documents_sha256=manifest["artifacts"][DOCUMENTS_NAME]["sha256"],
            documents=documents,
            by_url=MappingProxyType(by_url),
            condition_metadata=MappingProxyType(condition_metadata),
            recipe_version=recipe_version,
            embedding_identity=embedding_identity,
            source_records_sha256=source_digest.hexdigest(),
        )
