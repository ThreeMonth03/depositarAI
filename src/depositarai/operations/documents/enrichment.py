"""Keep the texts of files that the catalog of the site already has."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
from datetime import datetime
from pathlib import Path

from depositarai import private_io
from depositarai.catalog import resources
from depositarai.catalog.build import normalize
from depositarai.catalog.bundle import RESOURCE_CONTEXT_NAME
from depositarai.operations.documents import source
from depositarai.operations.metadata_sync import storage

_FILE_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2})?(?:[.,][0-9]+)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)?\Z"
)


def _catalog_artifact(bundle_path, manifest_sha256, name):
    """Read a file of a sealed catalog again, and compare it with its digest.

    The build reads the catalog for some time after it was checked first.
    """
    changed = ValueError("The files of the catalog have changed.")
    descriptor = private_io.open_directory(bundle_path, mode=0o500)
    try:
        manifest = storage.read_manifest(
            descriptor, bundle_path, manifest_sha256, changed, ValueError
        )
        artifact = manifest["artifacts"][name]
        raw = private_io.read_file(
            descriptor, name, mode=0o400, max_bytes=64 * 1024**2
        )
    finally:
        os.close(descriptor)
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


def catalog_lines(bundle_path, manifest_sha256, name):
    """Return the lines of one file of a sealed catalog, one per dataset."""
    raw = _catalog_artifact(Path(bundle_path), manifest_sha256, name)
    return raw.split(b"\n")[:-1]


def snapshot_resources(bundle_path, manifest_sha256):
    """Return the files of each dataset, as the source describes them."""
    lines = catalog_lines(bundle_path, manifest_sha256, "source.jsonl.gz")
    return {
        row["id"].casefold(): {
            item.get("id"): item for item in row.get("resources") or []
        }
        for row in map(json.loads, lines)
    }


def _valid_file_timestamp(value):
    # fromisoformat also accepts dates alone and normalizes offset minutes
    # above 59. The lexical check rules those out before calendar validation.
    if value is None or _FILE_TIMESTAMP.fullmatch(value) is None:
        return False
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def carry_identity(resource):
    """Name a version of a file, or None if its entry can't tell it."""
    try:
        identity = source.source_identity(resource)
    except source.SourceError:
        return None
    if identity["declared_size"] is None or not _valid_file_timestamp(
        identity["declared_last_modified"]
    ):
        return None
    # These extra CKAN signals are optional. Compare them whenever supplied.
    return identity, resource.get("hash"), resource.get("metadata_modified")


def _carry_dataset(entries, before, after, dataset_url):
    carried = []
    for entry in entries:
        context = entry["context"]
        identifier = context["resource_id"]
        old, new = before[identifier], after.get(identifier)
        old_identity, new_identity = carry_identity(old), carry_identity(new)
        if old_identity is None or new_identity is None:
            continue
        if old_identity != new_identity:
            continue
        context = {
            **context,
            "url": resources.resource_url(dataset_url, identifier),
        }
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


def carry_forward(bundle_path, bundle, built, candidate):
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
