"""Private state and operation receipts for the local metadata sync."""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

from search.operations.config import ProductConfig
from search.operations.shared import (
    namespace,
    native_traces,
    persistent_usage,
    private_io,
)
from search.serialization import strict_json

MAX_BYTES = 1024 * 1024
MAX_OPERATIONS = 128
CATALOG_RETIREMENT = "catalog-retirement.json"
RETIRED_BINDING_MARKERS = ("binding-owner.json", "binding-reservation.json")
CONFIGURATION_MISMATCH = "product_state_configuration_mismatch"
RECOVERY_REQUIRED = "product_operation_recovery_required"
LEGACY_DUAL_HOST_STATE = "legacy_dual_host_state"
OPERATION_BUSY = "product_operation_busy"
ERROR_CODES = frozenset(
    {
        CONFIGURATION_MISMATCH,
        RECOVERY_REQUIRED,
        LEGACY_DUAL_HOST_STATE,
        OPERATION_BUSY,
    }
)


class ProductStateError(ValueError):
    """A fixed product state admission diagnostic."""

    def __init__(self, code, *, legacy_state_file=None):
        super().__init__(code)
        self.legacy_state_file = legacy_state_file


def _owned_file(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
    ):
        raise ValueError("product_state_file_unsafe")


class StateStore:
    """One directory FD retained while the caller holds its operation lock."""

    def __init__(self, root: Path, fd: int, *, lock_fd: int | None = None):
        self.root, self.fd = root, fd
        self._lock_fd = lock_fd

    def _check_directory(self):
        private_io.verify_directory(self.fd, self.root)

    def verify_lock(self):
        self._check_directory()
        if self._lock_fd is None:
            raise ValueError("product_state_lock_changed")
        _verify_operation_lock(self.fd, self._lock_fd)

    @staticmethod
    def _name(name):
        if (
            type(name) is not str
            or not name.endswith(".json")
            or not name.replace("-", "").replace(".", "").isalnum()
            or len(name) > 100
        ):
            raise ValueError("product_state_name_invalid")

    def read(self, name):
        self._name(name)
        self._check_directory()
        data = private_io.read_file(
            self.fd, name, mode=0o600, max_bytes=MAX_BYTES
        )
        try:
            return strict_json(data)
        except ValueError as error:
            if error.args == ("duplicate JSON key",):
                raise ValueError("product_state_duplicate_key") from None
            if error.args == ("invalid JSON number",):
                raise ValueError("product_state_nonfinite") from None
            raise

    def write(self, name, value, *, replace=False):
        self._name(name)
        self._check_directory()
        if replace:
            try:
                self.read(name)
            except FileNotFoundError:
                pass
        private_io.write_json(
            self.fd, name, value, replace=replace, max_bytes=MAX_BYTES
        )


def _marker(config):
    identity = _identity(config)
    if config.model_digests is not None:
        identity["model_digests"] = config.model_digests.to_dict()
    return _marker_record(
        1 if config.model_digests is None else 2,
        hashlib.sha256(private_io.canonical(identity)).hexdigest(),
    )


def _marker_record(version, digest):
    return {
        "schema_version": version,
        "kind": "depositar-ai-product",
        "configuration_sha256": digest,
    }


def _identity(config):
    identity = config.to_dict()
    # Freshness and release-specific website policies can change independently
    # of GPU and storage ownership.
    identity.pop("cache_ttl_seconds")
    identity.pop("native_public_entry", None)
    identity.pop(native_traces.FIELD, None)
    if "heartbeat" in identity:
        # Existing markers include the default of this retired setting.
        identity["heartbeat"]["host_check"] = "frontend"
    if config.model_digests is not None:
        for role in config.model_roots():
            del identity[f"{role}_model_root"]
        identity.pop("model_volume", None)
        del identity["model_digests"]
    return identity


def _matches_marker(actual, expected):
    return (
        type(actual) is dict
        and type(actual.get("schema_version")) is int
        and actual == expected
    )


def sync_failure_name(operation_id):
    return f"sync-failure-{operation_id}.json"


def operation_receipts(store):
    """Read every receipt, including those of commands that are gone."""
    values = []
    for name in sorted(os.listdir(store.fd)):
        if not name.startswith("op-"):
            continue
        if re.fullmatch(r"op-[0-9a-f]{32}\.json", name) is None:
            raise ValueError("product_operation_receipt_invalid")
        value = store.read(name)
        if (
            type(value) is not dict
            or type(value.get("schema_version")) is not int
            or value["schema_version"] != 1
            or value.get("status") not in ("started", "staged", "failed")
        ):
            raise ValueError("product_operation_receipt_invalid")
        values.append(value)
    return values


def _admit_marker(store, config, *, create):
    """Verify or initialize the marker using the retained state directory."""
    expected = _marker(config)
    try:
        marker = store.read("product.json")
    except FileNotFoundError:
        if not create or set(os.listdir(store.fd)) != {"operations.lock"}:
            raise ValueError("product_state_unmarked_nonempty") from None
        marker = None
    else:
        if not _matches_marker(marker, expected):
            raise ProductStateError(CONFIGURATION_MISMATCH)
    if marker is None:
        store.write("product.json", expected)


def unmanaged_state_names(store):
    """Read locked state entries after checking the namespace and markers."""
    # The retained FD identifies the leaf. Its ancestors must also prevent
    # other accounts from replacing path components.
    namespace.check_directory(store.root, private=True)
    store._check_directory()
    names = set(os.listdir(store.fd))
    for marker in RETIRED_BINDING_MARKERS:
        # Presence alone fences the operation, even for a damaged marker.
        if marker in names:
            raise ProductStateError(
                LEGACY_DUAL_HOST_STATE, legacy_state_file=marker
            )
    return names


def _admit_operation(store):
    """Validate all prior intents before a new receipt."""
    try:
        names = unmanaged_state_names(store)
    except namespace.NamespaceError:
        raise ValueError("product_operation_provider_managed") from None
    if CATALOG_RETIREMENT in names:
        raise ProductStateError(RECOVERY_REQUIRED)
    receipts = operation_receipts(store)
    # Reserve room for both the intent and atomic completion. The existing
    # lock covers the check, execution, and final receipt publication.
    # A sync failure companion is written after the intent has been replaced.
    receipt_bytes = persistent_usage.directory_bytes(
        store.fd,
        filter(persistent_usage.operation_receipt_entry, os.listdir(store.fd)),
    )
    if (
        len(receipts) >= MAX_OPERATIONS
        or receipt_bytes + 2 * MAX_BYTES > persistent_usage.RECEIPT_BYTES
    ):
        raise ValueError("product_operation_retention_limit")
    if any(receipt["status"] == "started" for receipt in receipts):
        raise ProductStateError(RECOVERY_REQUIRED)


def _verify_operation_lock(root_fd, lock_fd):
    info = os.fstat(lock_fd)
    _owned_file(info)
    named = os.stat("operations.lock", dir_fd=root_fd, follow_symlinks=False)
    if private_io.identity(info) != private_io.identity(named):
        raise ValueError("product_state_lock_changed")


@contextmanager
def _locked_store(root, *, create):
    root_fd = private_io.open_directory(root, create=create)
    lock_fd = None
    try:
        try:
            fd = os.open(
                "operations.lock", os.O_RDWR | os.O_NOFOLLOW, dir_fd=root_fd
            )
        except FileNotFoundError:
            if not create:
                raise
            if os.listdir(root_fd):
                raise ValueError("product_state_unmarked_nonempty") from None
            lock_fd = os.open(
                "operations.lock",
                os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=root_fd,
            )
            fd = lock_fd
            os.fsync(root_fd)
        lock_fd = fd
        _owned_file(os.fstat(fd))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProductStateError(OPERATION_BUSY) from None
        _verify_operation_lock(root_fd, fd)
        yield StateStore(root, root_fd, lock_fd=fd)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(root_fd)


@contextmanager
def locked_state(config: ProductConfig, *, create=False):
    """Reject incompatible state and concurrent operations."""
    with _locked_store(config.state_root, create=create) as store:
        _admit_marker(store, config, create=create)
        yield store


@contextmanager
def operation(store: StateStore, revision: str, *, record_failure):
    """Leave a started receipt on SIGKILL; failures never become success
    receipts.
    """
    _admit_operation(store)
    operation_id = uuid.uuid4().hex
    receipt = f"op-{operation_id}.json"
    value = {
        "schema_version": 1,
        "operation": "sync",
        "source_revision": revision,
        "status": "started",
        "active_changed": False,
    }
    store.write(receipt, value)
    outcome = {}
    try:
        yield outcome
    except Exception as error:
        store.write(
            receipt,
            {**value, "status": "failed", "error_type": type(error).__name__},
            replace=True,
        )
        record_failure(operation_id, error)
        raise
    store.write(
        receipt, {**value, "status": "staged", **outcome}, replace=True
    )
