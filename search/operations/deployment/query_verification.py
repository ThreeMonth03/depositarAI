"""Carry projection verification through one uninterrupted deployment."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict
import hashlib
from ipaddress import IPv4Network, IPv6Network
import json
import logging
import os
from pathlib import Path, PurePath
import re
import time
import uuid

from search.operations.catalog import execution, query
from search.operations.deployment.public_entry.profile import (
    load_public_entry_config,
)
from search.operations.shared import persistent_usage, private_io
from search.operations.state import operation
from search.serialization import strict_json


OPERATION_ENV = "DEPOSITARAI_DEPLOYMENT_OPERATION_ID"
MAX_BYTES = 1024 * 1024
MAX_AGE_NS = 30 * 60 * 10**9
CACHE_FILE = "verification.json"
STEPS = ("start-release", "prepare-gateway", "activate-gateway")
RECEIPT = re.compile(r"op-[0-9a-f]{32}\.json")
OPERATION_ID = re.compile(r"[0-9a-f]{32}")
SHA256 = re.compile(r"[0-9a-f]{64}")
# Linux filesystem magic numbers. Allow only known local filesystems.
_LOCAL_FILESYSTEMS = {0x01021994, 0x58465342, 0xEF53}  # tmpfs, XFS, ext
_CURRENT = ContextVar("deployment_query_verification", default=None)
_OPERATION = ContextVar("deployment_operation_id")
_UNAVAILABLE = (OSError, ValueError, TypeError, KeyError, RecursionError)
_CLEANUP_FAILED = "query_verification_cache_cleanup_failed"
_LOGGER = logging.getLogger(__name__)


@contextmanager
def deployment(operation_id):
    """Supply a deployment identity to each granular operation in scope."""
    token = _OPERATION.set(operation_id)
    try:
        yield
    finally:
        _OPERATION.reset(token)


def new_deployment():
    return deployment(uuid.uuid4().hex)


def operation_id():
    """Read the entry point's ID or the manual deployment's shell ID."""
    value = _OPERATION.get(os.environ.get(OPERATION_ENV))
    if type(value) is str and OPERATION_ID.fullmatch(value):
        return value
    return None


def _filesystem_type(fd):
    try:
        import ctypes

        fstatfs = ctypes.CDLL(None, use_errno=True).fstatfs
    except (ImportError, AttributeError):
        raise OSError("runtime_statfs_unavailable") from None
    # f_type is the first native word of Linux struct statfs. The aligned
    # buffer accommodates the full result on both 32-bit and 64-bit hosts.
    result = (ctypes.c_long * 32)()
    fstatfs.argtypes = (ctypes.c_int, ctypes.c_void_p)
    fstatfs.restype = ctypes.c_int
    if fstatfs(fd, ctypes.byref(result)) != 0:
        raise OSError(ctypes.get_errno(), "runtime_statfs_failed")
    return result[0]


class RuntimeStorageError(ValueError):
    """A fixed reason the runtime directory cannot hold proofs."""


def cache_directory(state_root):
    """Locate this product's disposable records on the operator's host."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return None
    namespace = hashlib.sha256(os.fsencode(state_root)).hexdigest()
    return Path(runtime) / f"depositar-query-cache-{namespace}"


class LocalCache:
    """Use a cache directory within the authenticated local runtime root."""

    def __init__(self, directory):
        self.directory = directory
        try:
            self.fd = private_io.open_directory(directory.parent)
        except (OSError, ValueError):
            raise RuntimeStorageError("runtime_directory_unsafe") from None
        try:
            self.check()
        except BaseException:
            os.close(self.fd)
            raise

    def check(self):
        try:
            private_io.verify_directory(self.fd, self.directory.parent)
        except (OSError, ValueError):
            raise RuntimeStorageError("runtime_directory_unsafe") from None
        try:
            filesystem = _filesystem_type(self.fd)
        except OSError:
            raise RuntimeStorageError("runtime_statfs_failed") from None
        if filesystem not in _LOCAL_FILESYSTEMS:
            raise RuntimeStorageError("runtime_filesystem_untrusted")

    @contextmanager
    def _open(self, *, create=False):
        self.check()
        try:
            fd = private_io.open_child_directory(
                self.fd, self.directory.name, create=create
            )
        except FileExistsError:
            fd = private_io.open_child_directory(self.fd, self.directory.name)
        try:
            if os.fstat(fd).st_dev != os.fstat(self.fd).st_dev:
                raise RuntimeStorageError("runtime_filesystem_untrusted")
            private_io.verify_directory(fd, self.directory)
            yield fd
            private_io.verify_directory(fd, self.directory)
        finally:
            os.close(fd)

    def read(self):
        with self._open() as fd:
            return strict_json(
                private_io.read_file(
                    fd, CACHE_FILE, mode=0o600, max_bytes=MAX_BYTES
                )
            )

    def write(self, record):
        from search.operations.deployment import cutover

        encoded = private_io.canonical(
            {"record": record, "sha256": execution.digest_record(record)}
        )
        if len(encoded) > MAX_BYTES:
            raise ValueError("query_verification_cache_record_too_large")
        self.check()
        pending = persistent_usage.publication_bytes(self.fd, len(encoded))
        cutover.reserve_cache_space(self.fd, pending)
        with self._open(create=True) as fd:
            _unlink(fd, CACHE_FILE)
            private_io.write_file(fd, CACHE_FILE, encoded, max_bytes=MAX_BYTES)

    def discard(self):
        try:
            with self._open() as fd:
                for name in os.listdir(fd):
                    if name == CACHE_FILE or name.startswith(".record-"):
                        try:
                            _unlink(fd, name)
                        except OSError:
                            _LOGGER.warning(_CLEANUP_FAILED)
                os.fsync(fd)
        except FileNotFoundError:
            pass
        except _UNAVAILABLE:
            _LOGGER.warning(_CLEANUP_FAILED)


def _unlink(fd, name):
    try:
        os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        pass


def discard(store):
    """Drop disposable verification after stop or retirement."""
    directory = cache_directory(store.root)
    if directory is None:
        return
    try:
        cache = LocalCache(directory)
        try:
            cache.discard()
        finally:
            os.close(cache.fd)
    except _UNAVAILABLE:
        _LOGGER.warning(_CLEANUP_FAILED)


def _clock():
    try:
        return (
            Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            time.clock_gettime_ns(time.CLOCK_BOOTTIME),
        )
    except (OSError, AttributeError, ValueError):
        return None


def _fresh(record):
    clock = _clock()
    if clock is None:
        return False
    boot, ticks = clock
    verified = record["verified_ns"]
    return (
        record["boot"] == boot
        and type(verified) is int
        and 0 <= ticks - verified < MAX_AGE_NS
    )


def _receipts(store):
    return sorted(
        name for name in os.listdir(store.fd) if RECEIPT.fullmatch(name)
    )


def _is_previous(store, record, current, name):
    producer = record["producer"]
    before = [receipt for receipt in _receipts(store) if receipt != current]
    if producer not in before or record["receipts_sha256"] != (
        execution.digest_record(before)
    ):
        return False
    receipt = store.read(producer)
    return (
        receipt["status"] == "staged"
        and receipt["operation"] == STEPS[STEPS.index(name) - 1]
    )


def _load(local, store, receipt, name, operation_id):
    if name == STEPS[0]:
        return None, "first_check"
    try:
        entry = local.read()
        proof = entry["record"]
        if not _valid_proof(proof, entry["sha256"]):
            return None, "proof_invalid"
        if proof["operation_id"] != operation_id:
            return None, "operation_id_changed"
        if not _is_previous(store, proof, receipt, name):
            return None, "previous_receipt_unconfirmed"
        if not _fresh(proof):
            return None, "proof_expired"
        return proof, None
    except RuntimeStorageError:
        raise
    except _UNAVAILABLE:
        return None, "proof_unavailable"


def _valid_proof(proof, digest):
    return (
        proof["schema_version"] == 1
        and execution.digest_record(proof) == digest
        and SHA256.fullmatch(proof.get("binding", "")) is not None
        and RECEIPT.fullmatch(proof["origin"]) is not None
        and type(proof["pages"]) is list
        and len(proof["pages"]) == 2
    )


def _containers(rows):
    return {
        row["Id"]: {
            "started_at": row["State"]["StartedAt"],
            "image": row["Image"],
            "config": row["Config"],
            "host_config": row["HostConfig"],
            "mounts": sorted(
                row["Mounts"], key=lambda mount: mount["Destination"]
            ),
        }
        for row in rows
    }


def _config_value(value):
    if isinstance(value, (PurePath, IPv4Network, IPv6Network)):
        return str(value)
    raise TypeError("query_verification_config_value_invalid")


def _config_record(config):
    """Normalize every field of the already parsed product configuration."""
    return json.loads(json.dumps(asdict(config), default=_config_value))


def release_manifest(
    images, models, inference_images, inference_identity, key
):
    """Collect the complete sealed records common to release and gateway."""
    return {
        "images": images,
        "models": models,
        "inference_images": inference_images,
        "inference_identity": inference_identity,
        "api_key_authority": key,
    }


class Observation:
    def __init__(self, host, step, check):
        self.host, self.step, self.check = host, step, check

    def binding(self, context, authority, snapshot, materials):
        try:
            return self._binding(context, authority, snapshot, materials)
        except _UNAVAILABLE:
            return None

    def _binding(self, context, authority, snapshot, materials):
        proof, rows, network = snapshot
        admin, ca = materials
        host = self.host
        config = context["config"]
        entry = config.native_public_entry
        profile = (
            load_public_entry_config(
                entry.config_file, repo_root=context["repo"]
            )
            if entry is not None
            else None
        )
        return execution.digest_record(
            {
                "config": _config_record(config),
                "public_entry": (
                    _config_record(profile) if profile is not None else None
                ),
                "release_id": host.compose["name"],
                "deployment_id": self.step.operation_id,
                "release": {
                    "manifest": host.query_manifest,
                    "compose": host.compose,
                    "inference_compose": host.inference_compose,
                    "inference_runtime": host.query_inference,
                    "inference_containers": _containers(
                        host.query_inference_rows
                    ),
                    "runtime": _containers(host.query_release_rows),
                    "candidate": self.step.store.read("candidate.json"),
                    "catalog_plan": context["plan"],
                    "catalog_compose": context["compose"],
                    "source_revision": context["source_revision"],
                    "query_authority": authority,
                    "catalog_network": proof,
                    "catalog_attachments": {
                        identifier: network["Containers"][identifier]
                        for identifier in proof["container_ids"].values()
                    },
                    "catalog_runtime": _containers(rows),
                    "admin_sha256": hashlib.sha256(admin.encode()).hexdigest(),
                    "ca_sha256": hashlib.sha256(ca).hexdigest(),
                },
            }
        )

    def match(self, binding):
        pages, reason = self.step.match(binding)
        if pages is None:
            self.fallback(reason)
        else:
            self.check.update(
                mode="reused", origin_operation=self.step.proof["origin"]
            )
        return pages

    def capturing(self):
        return self.step.local is not None

    def fresh(self):
        try:
            self.step.local.check()
        except RuntimeStorageError as error:
            self.step.close_local()
            self.step.reason = str(error)
            self.fallback(self.step.reason)
            return False
        if not _fresh(self.step.proof):
            self.fallback("proof_expired")
            return False
        return True

    def fallback(self, reason):
        self.check.pop("origin_operation", None)
        self.check.update(mode="full", reason=reason)

    def complete(self, binding, pages, *, reused):
        if binding is None or not self.host.query_release_rows:
            self.step.proof = None
        else:
            self.step.complete(binding, pages, reused=reused)


class Step:
    def __init__(self, store, name, outcome):
        self.store, self.name, self.outcome = store, name, outcome
        self.operation_id = operation_id()
        self.receipt = outcome.receipt
        self.local, self.proof = None, None
        self.checked = False
        self.checks = []
        self.reason = self._load_local()

    def _load_local(self):
        if self.name not in STEPS:
            return "reuse_not_supported"
        if self.operation_id is None:
            return "operation_id_missing"
        directory = cache_directory(self.store.root)
        if directory is None:
            return "runtime_directory_missing"
        try:
            self.local = LocalCache(directory)
            self.proof, reason = _load(
                self.local,
                self.store,
                self.receipt,
                self.name,
                self.operation_id,
            )
        except RuntimeStorageError as error:
            self.close_local()
            return str(error)
        return reason

    def close_local(self):
        if self.local is not None:
            os.close(self.local.fd)
            self.local = None
        self.proof = None

    def match(self, binding):
        if binding is None:
            return None, "binding_unavailable"
        if self.proof is None:
            return None, self.reason
        if not _fresh(self.proof):
            return None, "proof_expired"
        if self.proof["binding"] == binding:
            return self.proof["pages"], None
        return None, "binding_changed"

    def complete(self, binding, pages, *, reused):
        self.checked = True
        if not reused and self.local is not None:
            self.proof = self._new_proof(binding, pages)
            self.reason = "proof_unavailable"

    def _new_proof(self, binding, pages):
        clock = _clock()
        if clock is None:
            return None
        boot, tick = clock
        return {
            "schema_version": 1,
            "operation_id": self.operation_id,
            "boot": boot,
            "verified_ns": tick,
            "origin": self.receipt,
            "binding": binding,
            "pages": list(pages),
        }

    def finish(self, *, succeeded):
        evidence = {
            "schema_version": 1,
            "receipt": self.receipt,
            "operation_id": self.operation_id,
            "status": "staged" if succeeded else "failed",
            "checks": self.checks,
        }
        self.outcome.query_verification = evidence
        if succeeded:
            self._publish(evidence)

    def _publish(self, evidence):
        if (
            self.local is None
            or self.name == STEPS[-1]
            or not self.checked
            or self.proof is None
            or not _fresh(self.proof)
        ):
            return
        try:
            record = {
                **self.proof,
                "producer": self.receipt,
                "receipts_sha256": execution.digest_record(
                    _receipts(self.store)
                ),
            }
            self.local.write(record)
        except _UNAVAILABLE:
            # Publication is optional once the operation receipt is committed.
            self.local.discard()
            evidence["proof_status"] = "unavailable"


@contextmanager
def step(store, name, revision):
    """Report checks and optionally cache the last confirmed proof."""
    current = None
    try:
        with operation(store, name, revision) as outcome:
            current = Step(store, name, outcome)
            token = _CURRENT.set(current)
            try:
                yield outcome
            finally:
                _CURRENT.reset(token)
    except BaseException as error:
        if current is not None:
            current.finish(succeeded=False)
            error.query_verification = current.outcome.query_verification
        raise
    else:
        current.finish(succeeded=True)
    finally:
        if current is not None:
            current.close_local()


def verify(context, host, *, deadline=None):
    options = {} if deadline is None else {"deadline": deadline}
    current = _CURRENT.get()
    if current is None:
        return query.verify_authority(
            context, observe_runtime=host.observe, **options
        )
    check = {"mode": "full", "status": "failed"}
    current.checks.append(check)
    if current.name in STEPS and host.peer is None:
        if current.local is not None:
            options["verification"] = Observation(host, current, check)
        else:
            check["reason"] = current.reason
    else:
        current.proof = None
        current.reason = "reuse_not_supported"
        check["reason"] = "reuse_not_supported"
    authority = query.verify_authority(
        context, observe_runtime=host.observe, **options
    )
    check["status"] = "verified"
    return authority


def observing():
    current = _CURRENT.get()
    return current is not None and current.name in STEPS


def modes(evidence):
    """Summarize the authority checks in a child operation's report."""
    if evidence is None:
        return {}
    return {
        "query_verification_modes": [row["mode"] for row in evidence["checks"]]
    }
