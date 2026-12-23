"""Private state and operation receipts for the local metadata sync."""

from __future__ import annotations

import os
import re
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path

from depositarai import private_io
from depositarai.operations.shared import (
    namespace,
    paths,
    persistent_usage,
)
from depositarai.serialization import strict_json

MAX_BYTES = 1024 * 1024
MAX_OPERATIONS = 128
CATALOG_RETIREMENT = "catalog-retirement.json"
RETIRED_BINDING_MARKERS = ("binding-owner.json", "binding-reservation.json")
# Older versions marked their folder with this file. They had more commands,
# so such a folder can hold files that this version does not know.
OLD_MARKER = "product.json"
OWN_NAMES = frozenset(
    {
        "operations.lock",
        "cache",
        "candidate.json",
        CATALOG_RETIREMENT,
        *RETIRED_BINDING_MARKERS,
    }
)
RECOVERY_REQUIRED = "product_operation_recovery_required"
LEGACY_DUAL_HOST_STATE = "legacy_dual_host_state"
OPERATION_BUSY = "product_operation_busy"
ERROR_CODES = frozenset(
    {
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


class StateStore:
    """One directory FD retained while the caller holds its operation lock."""

    def __init__(self, root: Path, fd: int):
        self.root, self.fd = root, fd

    def _check_directory(self):
        private_io.verify_directory(self.fd, self.root)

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
            with suppress(FileNotFoundError):
                self.read(name)
        private_io.write_json(
            self.fd, name, value, replace=replace, max_bytes=MAX_BYTES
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


def _open_lock(root_fd, *, create):
    """Open the lock, or create it to mark an empty folder as product state.

    `private_io.lock_file` would adopt a lock that somebody else creates or
    replaces during these steps. Here that must stop the initialization.
    """
    flags = os.O_RDWR | os.O_NOFOLLOW
    try:
        return os.open("operations.lock", flags, dir_fd=root_fd)
    except FileNotFoundError:
        if not create:
            raise
    if os.listdir(root_fd):
        raise ValueError("product_state_unmarked_nonempty")
    flags |= os.O_CREAT | os.O_EXCL
    fd = os.open("operations.lock", flags, 0o600, dir_fd=root_fd)
    try:
        os.fsync(root_fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _refuse_foreign_files(root_fd):
    names = set(os.listdir(root_fd))
    if OLD_MARKER not in names and any(
        name not in OWN_NAMES
        and not persistent_usage.operation_receipt_entry(name)
        for name in names
    ):
        raise ValueError("product_state_unmarked_nonempty")


@contextmanager
def locked_state(root, *, create=False):
    """Open a private folder outside the checkout for one operation."""
    root = Path(root)
    if root == Path.home() or paths.paths_overlap(
        root, paths.repository_root()
    ):
        raise ValueError("product_path_not_dedicated")
    if create and not root.exists():
        # Only create the folder below another private folder.
        os.close(private_io.open_directory(root.parent))
    root_fd = private_io.open_directory(root, create=create)
    try:
        with private_io.hold_lock(
            _open_lock(root_fd, create=create),
            root_fd,
            "operations.lock",
            busy=ProductStateError(OPERATION_BUSY),
            unsafe=ValueError("product_state_file_unsafe"),
            changed=ValueError("product_state_lock_changed"),
        ):
            _refuse_foreign_files(root_fd)
            yield StateStore(root, root_fd)
    finally:
        os.close(root_fd)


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
