"""Records, lock and identity of one catalog build in its private folder."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.operations.metadata_sync import storage
from depositarai.operations.shared.digests import canonical_json_sha256


def digest_record(value: Mapping[str, Any]):
    return canonical_json_sha256(value)


def read_record(root: Path, name: str):
    descriptor = private_io.open_directory(root)
    try:
        return storage.read_record(descriptor, name)
    finally:
        os.close(descriptor)


def write_record(
    root: Path, name: str, value: Mapping[str, Any], *, replace: bool = False
):
    descriptor = private_io.open_directory(root)
    try:
        private_io.verify_directory(descriptor, root)
        storage.write_record(descriptor, name, value, replace=replace)
    finally:
        os.close(descriptor)


def catalog_identity(context: Mapping[str, Any]):
    plan = context["plan"]
    return {
        "schema_version": 1,
        "project": plan["project"],
        "revision": plan["revision"],
        "bundle_id": context["bundle"].bundle_id,
        "manifest_sha256": plan["manifest_sha256"],
        "active_changed": False,
    }
