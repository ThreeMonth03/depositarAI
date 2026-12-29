"""Carry the file texts of the last catalog into the next one."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog import resources
from depositarai.catalog.build import normalize
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.layout import RESOURCE_CONTEXT_NAME
from depositarai.operations.documents import source
from depositarai.operations.metadata_sync import storage

_FILE_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2})?(?:[.,][0-9]+)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)?\Z"
)


def catalog_lines(bundle_path: str | Path, manifest_sha256: str, name: str):
    """Return the lines of one file of a sealed catalog, one per dataset.

    CatalogBundle.load has checked the catalog before. This reads the file
    again, bound to the same manifest.
    """
    changed = storage.SyncError("catalog changed after its verification")
    with private_io.opened_directory(bundle_path, mode=0o500) as descriptor:
        manifest = storage.read_manifest(
            descriptor, bundle_path, manifest_sha256, changed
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
    return expanded.split(b"\n")[:-1]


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
    """Reuse the file texts of the routed bundle if their entries are the same.

    Both bundles have passed CatalogBundle.load. Each text keeps the record of
    the program that read it.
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
    report: dict[str, Any] = {
        "carried_count": carried_count,
        "discarded_count": routed_count - carried_count,
    }
    return contexts, report
