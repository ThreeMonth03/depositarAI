"""Durable, private product-operation receipts; never infer deployment
success.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import stat
import uuid
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from search.operations.catalog.policy import DIRECT_WRITE_CODES
from search.operations.catalog.policy import (
    RuntimeError as CatalogRuntimeError,
)
from search.operations.config import (
    ProductConfig,
    _model_digests,
)
from search.operations.model_integrity import (
    ModelIntegrityError,
    admitted_cache,
    verify_model_digests,
)
from search.operations.shared import (
    namespace,
    native_traces,
    persistent_usage,
    private_io,
)
from search.operations.shared import release_diagnostics as diagnostics
from search.serialization import strict_json

MAX_BYTES = 1024 * 1024
MAX_OPERATIONS = 128
CATALOG_RETIREMENT = "catalog-retirement.json"
MODEL_MIGRATION = "model-identity-migration.json"
RETIRED_BINDING_MARKERS = ("binding-owner.json", "binding-reservation.json")
LEGACY_BOOTSTRAP_FILE = "--bootstrap"
OPERATIONS = frozenset(
    {
        "sync",
        "prepare-index",
        "start-index",
        "import-index",
        "reconcile-index",
        "build-vectors",
        "build-images",
        "build-catalog-images",
        "package-product",
        "prepare-query",
        "prepare-secrets",
        "start-inference",
        "start-release",
        "prepare-gateway",
        "activate-gateway",
        "switch-gateway",
        "recover-runtime",
        "stop-gateway",
        "stop-release",
        "stop-inference",
        "stop-catalog",
        "check-visibility",
        "withdraw-dataset",
        "restore-dataset",
    }
)


# Operations whose success writes the active pointer.
ROUTING_OPERATIONS = frozenset({"activate-gateway", "switch-gateway"})
# The error type of an operation whose process ended without an outcome.
INTERRUPTED = "OperationInterrupted"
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


class ActivationOutcomeError(ValueError):
    """An activation changed, or may have changed, before persistence
    failed.
    """

    def __init__(self, *, active_changed):
        if active_changed is not True and active_changed is not None:
            raise ValueError("product_activation_outcome_invalid")
        super().__init__("product_activation_outcome_unconfirmed")
        self.active_changed = active_changed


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
        # This invocation's write evidence, never an observation of live
        # services.
        self._activation_changed = False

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
        if name == "active.json":
            # A link/rename may succeed before fsync reports an IO failure.
            self._activation_changed = None
        private_io.write_json(
            self.fd, name, value, replace=replace, max_bytes=MAX_BYTES
        )
        if name == "active.json":
            self._activation_changed = True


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


def _migration_record(previous, current, digests):
    return {
        "schema_version": 1,
        "previous": previous,
        "current": current,
        "model_digests": digests.to_dict(),
    }


def _check_migration_marker(marker, version):
    digest = (
        marker.get("configuration_sha256") if type(marker) is dict else None
    )
    if (
        type(digest) is not str
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        or not _matches_marker(marker, _marker_record(version, digest))
    ):
        raise ModelIntegrityError("product_model_migration_record_invalid")


def _read_migration(store):
    try:
        record = store.read(MODEL_MIGRATION)
    except FileNotFoundError:
        return None
    if (
        type(record) is not dict
        or set(record)
        != {"schema_version", "previous", "current", "model_digests"}
        or type(record.get("schema_version")) is not int
        or record["schema_version"] != 1
    ):
        raise ModelIntegrityError("product_model_migration_record_invalid")
    _check_migration_marker(record["previous"], 1)
    _check_migration_marker(record["current"], 2)
    return record


def migrated_credential_binding(store, marker):
    """Keep the original credential receipt authority through relocation."""
    record = _read_migration(store)
    if record is None:
        return marker["configuration_sha256"]
    if record["current"] != marker:
        raise ModelIntegrityError("product_model_migration_record_invalid")
    return record["previous"]["configuration_sha256"]


def _receipt_active_changed(value):
    """Only a finished activation or switch sets the pointer; a finished
    gateway stop may have removed it. Every other receipt leaves it
    unchanged.
    """
    changed = value["active_changed"]
    if value["status"] == "staged" and value["operation"] == "stop-gateway":
        return changed is True or changed is False
    return changed is (
        value["operation"] in ROUTING_OPERATIONS
        and value["status"] == "staged"
    )


def sync_failure_name(operation_id):
    return f"sync-failure-{operation_id}.json"


def operation_receipts(store):
    return list(named_operation_receipts(store).values())


def _receipt_acceptance(value):
    return not any(key in value for key in diagnostics.KEYS) or (
        value["status"] == "failed"
        and value["operation"] == "start-release"
        and diagnostics.valid_fields(value)
    )


def _receipt_error_code(value):
    return "error_code" not in value or (
        value["operation"] == "build-vectors"
        and value["status"] == "failed"
        and value.get("error_type") == CatalogRuntimeError.__name__
        and type(value["error_code"]) is str
        and value["error_code"] in DIRECT_WRITE_CODES
    )


def _validate_operation_receipt(value):
    base = {
        "schema_version",
        "operation",
        "source_revision",
        "status",
        "active_changed",
    }
    if (
        type(value) is not dict
        or not base <= set(value)
        or set(value)
        - base
        - {
            "bundle_id",
            "manifest_sha256",
            "error_type",
            "error_code",
            "candidate_source_revision",
            *diagnostics.KEYS,
        }
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or type(value["operation"]) is not str
        or value["operation"] not in OPERATIONS
        or type(value["source_revision"]) is not str
        or re.fullmatch(r"[0-9a-f]{40}", value["source_revision"]) is None
        or type(value["status"]) is not str
        or value["status"] not in {"started", "staged", "failed"}
        or not _receipt_active_changed(value)
        or not _receipt_acceptance(value)
        or not _receipt_error_code(value)
    ):
        raise ValueError("product_operation_receipt_invalid")
    if "candidate_source_revision" in value and (
        type(value["candidate_source_revision"]) is not str
        or re.fullmatch(r"[0-9a-f]{40}", value["candidate_source_revision"])
        is None
        or value["candidate_source_revision"] == value["source_revision"]
    ):
        raise ValueError("product_operation_receipt_invalid")
    for key in ("bundle_id", "manifest_sha256"):
        if key in value and (
            type(value[key]) is not str
            or re.fullmatch(r"[0-9a-f]{64}", value[key]) is None
        ):
            raise ValueError("product_operation_receipt_invalid")
    if "error_type" in value and (
        type(value["error_type"]) is not str
        or re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,80}", value["error_type"])
        is None
    ):
        raise ValueError("product_operation_receipt_invalid")


def _read_operation_receipt(store, name, *, repair_switch):
    try:
        return store.read(name)
    except ValueError as error:
        if not repair_switch or error.args != ("private_io_file_unsafe",):
            raise

    def verify(value):
        store.verify_lock()
        _validate_operation_receipt(value)
        if (value["operation"], value["status"]) != (
            "switch-gateway",
            "started",
        ):
            raise ValueError("product_operation_receipt_invalid")

    # The recovery receipt may have been linked into place before its
    # temporary name was removed. Only the switch recovery path repairs it.
    return private_io.read_recoverable_json(
        store.fd, name, max_bytes=MAX_BYTES, verify=verify
    )


def named_operation_receipts(store, *, repair_switch=False):
    """Validate receipts, with optional repair for switch recovery."""
    values = {}
    for name in sorted(os.listdir(store.fd)):
        if not name.startswith("op-"):
            continue
        if re.fullmatch(r"op-[0-9a-f]{32}\.json", name) is None:
            raise ValueError("product_operation_receipt_invalid")
        value = _read_operation_receipt(
            store, name, repair_switch=repair_switch
        )
        _validate_operation_receipt(value)
        values[name] = value
    return values


def started_receipts(store, *, repair_switch=False):
    """Each started receipt by name, after strict validation of all."""
    return {
        name: value
        for name, value in named_operation_receipts(
            store, repair_switch=repair_switch
        ).items()
        if value["status"] == "started"
    }


def _failed(value, error_type):
    """Close a started receipt as failed; its original fields stay."""
    return {**value, "status": "failed", "error_type": error_type}


def _operation_failure(value, error):
    failed = _failed(value, type(error).__name__)
    if value["operation"] == "start-release":
        failed.update(diagnostics.fields(vars(error)))
    if (
        value["operation"] == "build-vectors"
        and type(error) is CatalogRuntimeError
        and len(error.args) == 1
        and type(error.args[0]) is str
        and error.args[0] in DIRECT_WRITE_CODES
    ):
        failed["error_code"] = error.args[0]
    return failed


def close_interrupted(store, name, value):
    """Record an operation whose process is gone as failed.

    The caller holds the product lock, which the original process held for
    its whole run, so that process has exited without an outcome. The
    receipt closes as ``operation`` closes a failure. Only for a run known
    not to have written the active pointer: a failed routing receipt
    records ``active_changed=false``.
    """
    if (
        type(value) is not dict
        or value.get("status") != "started"
        or value.get("active_changed") is not False
        or store.read(name) != value
    ):
        raise ValueError("product_operation_receipt_invalid")
    store.write(name, _failed(value, INTERRUPTED), replace=True)


def _admit_marker(store, config, *, create, inspect_models):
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
    # Legacy admission uses only the configuration hash. Migration owns
    # content verification of the original model roots.
    if inspect_models and config.model_digests is not None:
        _verify_admitted_models(store, config, expected)
    if marker is None:
        store.write("product.json", expected)


def _verify_admitted_models(store, config, marker):
    record = _read_migration(store)
    if record is not None:
        recorded_digests = _model_digests(record)
        current = _marker(replace(config, model_digests=recorded_digests))
        if record["current"] != marker or current != marker:
            raise ModelIntegrityError("product_model_migration_record_invalid")
    if config.model_volume is None:
        with admitted_cache(config):
            pass
    else:
        from search.operations import model_volume

        model_volume.admit(config)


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


def _unrelated_recovery(store, project):
    from search.operations.deployment import catalog_retire, catalog_stop

    if not isinstance(project, str) or not project.startswith(
        catalog_stop.PREFIX
    ):
        return False
    name = project.removeprefix(catalog_stop.PREFIX)
    try:
        return bool(
            catalog_stop.SLOT.fullmatch(name)
            and name != catalog_retire.pending_slot(store)
        )
    except (OSError, ValueError, TypeError, KeyError):
        return False


def _admit_operation(
    store, name, *, resume_revision=None, recovery_catalog=None
):
    """Validate an operation and all prior intents before a new receipt."""
    if name not in OPERATIONS:
        raise ValueError("product_operation_invalid")
    try:
        names = unmanaged_state_names(store)
    except namespace.NamespaceError:
        raise ValueError("product_operation_provider_managed") from None
    if CATALOG_RETIREMENT in names and not (
        name == "recover-runtime"
        and _unrelated_recovery(store, recovery_catalog)
    ):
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
        _resume_catalog_operation(store, name, resume_revision)


def _resume_catalog_operation(store, name, revision):
    """Close a matching interrupted catalog operation under the lock."""
    started = started_receipts(store)
    (receipt, value), *others = started.items()
    if (
        others
        or name not in {"prepare-query", "build-vectors"}
        or value["operation"] != name
        or value["source_revision"] != revision
    ):
        raise ProductStateError(RECOVERY_REQUIRED)
    # The product lock proves the original process exited. Catalog recovery
    # independently verifies its slot, runtime and operation-specific evidence.
    close_interrupted(store, receipt, value)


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
def locked_state(
    config: ProductConfig,
    *,
    create=False,
    inspect_models=True,
    cutover_step=None,
):
    """Reject incompatible state, altered models and concurrent operations."""
    with _locked_store(config.state_root, create=create) as store:
        if cutover_step is None:
            _admit_marker(
                store, config, create=create, inspect_models=inspect_models
            )
        else:
            from search.operations.deployment import cutover

            with cutover.track_step(store, cutover_step, completes=False):
                _admit_marker(
                    store, config, create=create, inspect_models=inspect_models
                )
        yield store


def _migration_target(original, target):
    if original.model_digests is not None or target.model_digests is None:
        raise ModelIntegrityError("product_model_migration_configs_invalid")
    before = _identity(replace(original, model_digests=target.model_digests))
    after = _identity(target)
    for field in before:
        if before[field] != after[field]:
            raise ProductStateError(CONFIGURATION_MISMATCH)


def update_model_configs(store, current, target):
    """Admit a target under the incumbent marker, including a model move."""
    if current.state_root != target.state_root:
        raise ProductStateError(CONFIGURATION_MISMATCH)
    if _marker(current) == _marker(target):
        return None
    if current.model_digests is None:
        _migration_plan(store, current, target)
        return current, target.model_digests
    saved, record, _legacy = _migration_plan(store, target, None)
    if saved is None or _marker(current) != record["current"]:
        raise ProductStateError(CONFIGURATION_MISMATCH)
    return target, _model_digests(record)


@contextmanager
def staging_state(target, current=None, *, create=False):
    """Stage replacement inputs without changing the incumbent marker."""
    if current is None:
        with locked_state(target, create=create) as store:
            yield store
        return
    with locked_state(current, inspect_models=False) as store:
        update_model_configs(store, current, target)
        if target.model_digests is not None:
            _verify_admitted_models(store, target, _marker(target))
        yield store


def migrate_model_state(original, target=None):
    """Migrate to verified content identity or restore the saved marker."""
    from search.operations.deployment import cutover

    with (
        _locked_store(original.state_root, create=False) as store,
        cutover.track_step(store, "migrate-model-state"),
    ):
        plan = _migration_plan(store, original, target)
    saved, record, was_legacy = plan
    # A blocked legacy NFS read must leave the product lock available.
    try:
        verify_model_digests(original, _model_digests(record))
    except cutover.CHECK_ERRORS:
        with (
            _locked_store(original.state_root, create=False) as store,
            cutover.track_step(store, "migrate-model-state"),
        ):
            raise
    with (
        _locked_store(original.state_root, create=False) as store,
        cutover.track_step(store, "migrate-model-state"),
    ):
        if _migration_plan(store, original, target) != plan:
            raise ProductStateError(CONFIGURATION_MISMATCH)
        with _migration_cache(target) as verify:
            verify()
            store.verify_lock()
            return _change_model_marker(
                store, saved, record, was_legacy, rollback=target is None
            )


@contextmanager
def _migration_cache(target):
    if target is None:
        yield lambda: None
    elif target.model_volume is None:
        with admitted_cache(target, deep=True) as (_, _, _, verify):
            yield verify
    else:
        from search.operations import model_volume

        before = model_volume.admit(target)

        def verify():
            if model_volume.admit(target) != before:
                raise ModelIntegrityError(
                    "product_model_cache_inventory_mismatch"
                )

        yield verify


def _migration_plan(store, original, target):
    unmanaged_state_names(store)
    if started_receipts(store):
        raise ProductStateError(RECOVERY_REQUIRED)
    saved = _read_migration(store)
    if target is None:
        if saved is None:
            raise ModelIntegrityError("product_model_migration_record_missing")
        target = replace(original, model_digests=_model_digests(saved))
    _migration_target(original, target)
    previous, current = _marker(original), _marker(target)
    record = _migration_record(previous, current, target.model_digests)
    actual = store.read("product.json")
    was_legacy = _matches_marker(actual, previous)
    if not was_legacy and not _matches_marker(actual, current):
        raise ProductStateError(CONFIGURATION_MISMATCH)
    if saved != record and (saved is not None or not was_legacy):
        raise ModelIntegrityError("product_model_migration_record_invalid")
    return saved, record, was_legacy


def _change_model_marker(store, saved, record, was_legacy, *, rollback):
    if saved is None:
        store.write(MODEL_MIGRATION, record)
    if was_legacy != rollback:
        store.write(
            "product.json",
            record["previous" if rollback else "current"],
            replace=True,
        )
    return {"status": "rolled-back" if rollback else "migrated"}


@contextmanager
def operation(
    store: StateStore,
    name: str,
    revision: str,
    *,
    on_started=None,
    record_failure=None,
    recovery_catalog=None,
):
    """Leave a started receipt on SIGKILL; failures never become success
    receipts.

    If supplied, call on_started with the receipt filename before yielding.
    """
    _admit_operation(
        store,
        name,
        resume_revision=revision,
        recovery_catalog=recovery_catalog,
    )
    operation_id = uuid.uuid4().hex
    receipt = f"op-{operation_id}.json"
    value = {
        "schema_version": 1,
        "operation": name,
        "source_revision": revision,
        "status": "started",
        "active_changed": False,
    }
    tracks_route = name in ROUTING_OPERATIONS or name == "stop-gateway"
    if tracks_route:
        store._activation_changed = False
    store.write(receipt, value)
    outcome = {}
    try:
        if on_started is not None:
            on_started(receipt)
        yield outcome
    except Exception as error:
        if tracks_route and store._activation_changed is not False:
            # Retain the started intent: a failed/unchanged receipt would lie,
            # and another write may mask the original storage failure.
            raise ActivationOutcomeError(
                active_changed=store._activation_changed
            ) from error
        store.write(receipt, _operation_failure(value, error), replace=True)
        if record_failure is not None:
            record_failure(operation_id, error)
        raise
    else:
        try:
            store.write(
                receipt, {**value, "status": "staged", **outcome}, replace=True
            )
        except Exception as error:
            if tracks_route and outcome.get("active_changed") is True:
                raise ActivationOutcomeError(active_changed=True) from error
            raise
