"""Profile explicitly selected public resources using bounded Fess
extraction.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.build.codec import strict_json
from depositarai.catalog.bundle import CatalogBundle
from depositarai.ckan_ids import CKAN_UUID
from depositarai.operations.metadata_sync import storage
from depositarai.operations.shared.digests import canonical_json_sha256

MAX_RESOURCES = 20
MAX_RECORD_BYTES = 512 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
ENCODINGS = frozenset({"utf-8", "cp950", "utf-16"})
HEADER_POLICIES = frozenset({"first_record", "absent"})
ERROR_CODES = frozenset(
    {
        "document_state_path_invalid",
        "document_selection_invalid",
        "document_catalog_changed",
        "document_resource_missing_or_ambiguous",
        "document_resource_format_unsupported",
        "document_state_lock_invalid",
        "document_state_busy",
        "document_profile_record_conflict",
        "document_extraction_cache_invalid",
        "document_extraction_cache_missing",
        "document_extraction_content_mismatch",
        "document_extraction_policy_invalid",
        "document_state_overlaps_catalog",
        "document_profile_cache_invalid",
        "document_state_changed",
    }
)


class PathFault(Enum):
    RELATIVE = "Use an absolute path."
    INDIRECT = "Use a path without symbolic links or .. components."
    GIT = "Choose a path without a .git component."
    REPOSITORY = "Choose a folder outside the Git repository."


class ProfileError(ValueError):
    """A profile boundary failed; the message is a fixed diagnostic code."""

    fault: PathFault | None = None


def _path_error(fault: PathFault):
    error = ProfileError("document_state_path_invalid")
    error.fault = fault
    return error


def digest(value: Any):
    return canonical_json_sha256(value)


def _external_root(path: str | Path):
    path = Path(path)
    if not path.is_absolute():
        raise _path_error(PathFault.RELATIVE)
    if path.resolve() != path:
        raise _path_error(PathFault.INDIRECT)
    if ".git" in path.parts:
        raise _path_error(PathFault.GIT)
    if any((parent / ".git").exists() for parent in (path, *path.parents)):
        raise _path_error(PathFault.REPOSITORY)
    return path


def read_named_record(path: str | Path, prefix: str, max_bytes: int):
    """Read a private canonical record whose file name holds its digest."""
    path = Path(path)
    parent = _external_root(path.parent)
    name = re.fullmatch(prefix + r"([0-9a-f]{64})\.json", path.name)
    if name is None:
        raise ValueError("record is not named after a digest")
    with private_io.opened_directory(parent) as descriptor:
        raw = private_io.read_file(
            descriptor, path.name, mode=0o600, max_bytes=max_bytes
        )
        private_io.verify_directory(descriptor, parent)
    value = strict_json(raw)
    digest = hashlib.sha256(raw).hexdigest()
    if digest != name[1] or private_io.canonical(value) != raw:
        raise ValueError("record does not match its file name")
    return digest, value


def _selected_resources(
    bundle_path: str | Path,
    manifest_sha256: str,
    resource_ids: Sequence[str],
    *,
    max_resources: int = MAX_RESOURCES,
    metadata_only: bool = False,
):
    if (
        not isinstance(resource_ids, (list, tuple))
        or not 1 <= len(resource_ids) <= max_resources
        or any(
            type(value) is not str or CKAN_UUID.fullmatch(value) is None
            for value in resource_ids
        )
        or len(set(resource_ids)) != len(resource_ids)
        or type(manifest_sha256) is not str
        or SHA256.fullmatch(manifest_sha256) is None
    ):
        raise ProfileError("document_selection_invalid")
    bundle_path = Path(bundle_path)
    bundle = CatalogBundle.load(
        bundle_path, expected_manifest_sha256=manifest_sha256
    )
    if metadata_only and any(
        row["resource_context"] for row in bundle.documents
    ):
        raise ProfileError("document_selection_invalid")
    expanded = _catalog_artifact(
        bundle_path, manifest_sha256, "corpus.v2.jsonl.gz"
    )
    requested = set(resource_ids)
    matches = {identifier: [] for identifier in resource_ids}
    for line in expanded.splitlines():
        dataset = json.loads(line)
        for resource in dataset["resources"]:
            if resource["id"] in requested:
                matches[resource["id"]].append(
                    (dataset["dataset_id"], resource)
                )
    if any(len(found) != 1 for found in matches.values()):
        raise ProfileError("document_resource_missing_or_ambiguous")
    selected = [matches[identifier][0] for identifier in resource_ids]
    if any(
        resource["format"].strip().upper() not in {"CSV", "PDF"}
        for _, resource in selected
    ):
        raise ProfileError("document_resource_format_unsupported")
    return selected


def _catalog_artifact(bundle_path: Path, manifest_sha256: str, name: str):
    """Read an artifact of an already validated bundle with its manifest
    binding.
    """
    changed = ProfileError("document_catalog_changed")
    with private_io.opened_directory(bundle_path, mode=0o500) as descriptor:
        manifest = storage.read_manifest(
            descriptor, bundle_path, manifest_sha256, changed, ValueError
        )
        artifact = manifest["artifacts"][name]
        raw = private_io.read_file(
            descriptor, name, mode=0o400, max_bytes=64 * 1024**2
        )
    if (
        hashlib.sha256(raw).hexdigest() != artifact["sha256"]
        or len(raw) != artifact["bytes"]
    ):
        raise changed
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        expanded = stream.read(artifact["expanded_bytes"] + 1)
    if len(expanded) != artifact["expanded_bytes"]:
        raise changed
    return expanded


@contextmanager
def _state(
    path: Path,
    *,
    create: bool = True,
    read_only: bool = False,
    on_lock: Callable[[Callable[[], None]], None] | None = None,
):
    """Hold private state and optionally expose its scoped lock verifier.

    The verifier checks the original/current held FD and its named entry;
    callers must invoke it before publishing, while this context is active.
    """
    if on_lock is not None and not callable(on_lock):
        raise ProfileError("document_state_lock_invalid")
    descriptor = private_io.open_directory(path, create=create)
    try:
        with private_io.lock_file(
            descriptor,
            ".profiles.lock",
            busy=ProfileError("document_state_busy"),
            unsafe=ProfileError("document_state_lock_invalid"),
            changed=ProfileError("document_state_lock_invalid"),
            create=create,
            shared=read_only,
        ) as verify:
            private_io.verify_directory(descriptor, path)
            if on_lock is not None:
                on_lock(verify)
            try:
                yield descriptor
            finally:
                try:
                    verify()
                    private_io.verify_directory(descriptor, path)
                except (OSError, ValueError) as error:
                    raise ProfileError("document_state_changed") from error
    except BlockingIOError as error:
        raise ProfileError("document_state_busy") from error
    finally:
        os.close(descriptor)


def _read_record(descriptor: int, name: str):
    try:
        return strict_json(
            private_io.read_file(
                descriptor, name, mode=0o600, max_bytes=MAX_RECORD_BYTES
            )
        )
    except FileNotFoundError:
        raise
    except (OSError, ValueError, TypeError) as error:
        raise ProfileError("document_profile_cache_invalid") from error


def _publish(descriptor: int, name: str, value: Mapping[str, Any]):
    try:
        private_io.write_json(
            descriptor, name, value, max_bytes=MAX_RECORD_BYTES
        )
    except FileExistsError:
        if private_io.canonical(
            _read_record(descriptor, name)
        ) != private_io.canonical(value):
            raise ProfileError("document_profile_record_conflict") from None


def _child(descriptor: int, name: str):
    try:
        return private_io.open_child_directory(descriptor, name, create=True)
    except FileExistsError:
        return private_io.open_child_directory(descriptor, name)


def extraction_identity(
    acquired: Mapping[str, Any],
    image: Mapping[str, Any],
    expected_format: str,
    encoding: str,
    header_policy: str,
):
    return {
        "schema_version": 1,
        "content_sha256": acquired["sha256"],
        "image_id": image["image_id"],
        "extractor_source_sha256": image["source_sha256"],
        "expected_format": expected_format,
        "encoding": encoding,
        "header_policy": header_policy,
    }


def _extraction(
    acquired: Mapping[str, Any],
    image: Mapping[str, Any],
    expected_format: str,
    encoding: str,
    header_policy: str,
    descriptor: int,
    container_name: str | None,
    *,
    cache_only: bool = False,
):
    from depositarai.operations.documents import extractor

    identity = extraction_identity(
        acquired, image, expected_format, encoding, header_policy
    )
    name = digest(identity) + ".json"
    try:
        record = _read_record(descriptor, name)
    except FileNotFoundError:
        if cache_only:
            raise ProfileError("document_extraction_cache_missing") from None
        result = extractor.extract(
            acquired["local_path"],
            expected_format,
            encoding,
            header_policy,
            image=image,
            container_name=container_name,
        )
        cache_hit = False
    else:
        if (
            type(record) is not dict
            or set(record) != {"identity", "result"}
            or private_io.canonical(record["identity"])
            != private_io.canonical(identity)
        ):
            raise ProfileError("document_extraction_cache_invalid")
        result = record["result"]
        cache_hit = True
    extractor.validate_report(
        result, expected_format=expected_format, header_policy=header_policy
    )
    if result["input_sha256"] != acquired["sha256"]:
        raise ProfileError("document_extraction_content_mismatch")
    if not cache_hit:
        _publish(descriptor, name, {"identity": identity, "result": result})
    return result, cache_hit


def profile_record(
    dataset_id: str,
    resource: Mapping[str, Any],
    manifest_sha256: str,
    acquired: Mapping[str, Any],
    result: Mapping[str, Any],
    image: Mapping[str, Any],
    encoding: str,
    header_policy: str,
):
    """Describe verified parser output using the selected manifest."""
    return {
        "schema_version": 1,
        "source": {
            "catalog_manifest_sha256": manifest_sha256,
            "dataset_id": dataset_id,
            "resource_id": resource["id"],
            "url_sha256": acquired["source_url_sha256"],
            "content_sha256": acquired["sha256"],
            "bytes": acquired["bytes"],
            "acquired_at": acquired["acquired_at"],
            "complete": True,
        },
        "extractor": {
            "image_id": image["image_id"],
            "source_sha256": image["source_sha256"],
        },
        "policy": {"encoding": encoding, "header_policy": header_policy},
        "result": result,
    }


def publish_profile(profiles: int, profile: Mapping[str, Any]):
    """Publish a normal profile or verify identical existing bytes."""
    profile_sha256 = digest(profile)
    _publish(profiles, profile_sha256 + ".json", profile)
    return profile_sha256


def process(
    dataset_id: str,
    resource: Mapping[str, Any],
    manifest_sha256: str,
    state_root: Path,
    image: Mapping[str, Any],
    encoding: str,
    header_policy: str,
    extractions: int,
    profiles: int,
    *,
    container_name: str,
):
    """Publish one immutable profile through the shared acquisition/parser
    path.
    """
    from depositarai.operations.documents import extractor, source

    extractor.operator_ids()
    acquired = source.acquire(state_root / "acquisition", resource)
    result, hit = _extraction(
        acquired,
        image,
        resource["format"].strip().upper(),
        encoding,
        header_policy,
        extractions,
        container_name,
    )
    profile = profile_record(
        dataset_id,
        resource,
        manifest_sha256,
        acquired,
        result,
        image,
        encoding,
        header_policy,
    )
    profile_sha256 = publish_profile(profiles, profile)
    return {
        "dataset_id": dataset_id,
        "resource_id": resource["id"],
        "status": result["status"],
        "profile_sha256": profile_sha256,
        "acquisition_cache_hit": acquired["cache_hit"],
        "extraction_cache_hit": hit,
    }
