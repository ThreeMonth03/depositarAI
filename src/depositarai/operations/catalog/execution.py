"""Records, lock and identity of one catalog build in its private folder."""

from __future__ import annotations

import os

from depositarai.operations.catalog.policy import RuntimeError as RuntimeError
from depositarai.operations.metadata_sync import storage
from depositarai.operations.shared import private_io
from depositarai.operations.shared.digests import canonical_json_sha256


def digest_record(value):
    return canonical_json_sha256(value)


def read_record(root, name):
    descriptor = private_io.open_directory(root)
    try:
        return storage.read_record(descriptor, name)
    finally:
        os.close(descriptor)


def write_record(root, name, value, *, replace=False):
    descriptor = private_io.open_directory(root)
    try:
        private_io.verify_directory(descriptor, root)
        storage.write_record(descriptor, name, value, replace=replace)
    finally:
        os.close(descriptor)


def catalog_identity(context):
    plan = context["plan"]
    return {
        "schema_version": 1,
        "project": plan["project"],
        "revision": plan["revision"],
        "bundle_id": context["bundle"].bundle_id,
        "manifest_sha256": plan["manifest_sha256"],
        "active_changed": False,
    }
