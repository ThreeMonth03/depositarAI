"""Records, lock and identity of one catalog build in its private folder."""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager

from search.operations.catalog.policy import (
    RuntimeError as RuntimeError,
)
from search.operations.metadata import storage
from search.operations.shared import private_io
from search.operations.shared.digests import canonical_json_sha256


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


@contextmanager
def operation_lock(context):
    directory = private_io.open_directory(context["root"])
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(directory)


def catalog_identity(context):
    plan = context["plan"]
    identity = {
        "schema_version": 1,
        "project": plan["project"],
        "revision": plan["revision"],
        "bundle_id": context["bundle"].bundle_id,
        "manifest_sha256": plan["manifest_sha256"],
        "active_changed": False,
    }
    if "service" not in context:
        identity.update(
            compose_sha256=plan["compose_sha256"],
            security_material_sha256=plan["security_material_sha256"],
        )
    return identity
