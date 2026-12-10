"""Retire stopped, unreferenced catalogs under the product and slot locks."""

from __future__ import annotations
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from time import monotonic
import re
import stat
from uuid import uuid4

from search.operations.catalog import (
    execution,
    reuse,
    vector_dependencies,
    volume_policy,
)
from search.operations.config import MODEL_VOLUME_NAME, _mounts
from search.operations.deployment import (
    catalog_stop,
    cutover,
    retirement_records,
    runtime_docker,
    teardown,
)
from search.operations.deployment.gateway import bindings
from search.operations.deployment.images import build as images
from search.operations.deployment.release import controller as releases
from search.operations.shared import private_io
from search.operations.state import (
    CATALOG_RETIREMENT,
    MAX_BYTES,
    ProductStateError,
    started_receipts,
    unmanaged_state_names,
)
from search.serialization import strict_json


KEEP_RECENT = 2
ARCHIVE = "retired-catalogs"
VOLUME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
BUNDLE = re.compile(r"sha256-([0-9a-f]{64})")
HEX = re.compile(r"[0-9a-f]{64}")
CACHE_PAYLOAD = re.compile(r"[0-9a-f]{64}\.json")
REFERENCES = {
    "catalog_stop_routed": "live_or_rollback",
    "catalog_stop_release_referenced": "release",
    "catalog_stop_candidate": "candidate",
}
ERROR_CODES = frozenset(
    "catalog_retire_" + code
    for code in (
        "invalid",
        "volume_changed",
        "volume_in_use",
        "pending",
        "daemon_changed",
        "daemon_root_invalid",
        "bind_unverified",
        "deadline",
    )
)


class CatalogRetireError(ValueError):
    """A closed retirement diagnostic."""


def _require(condition, code="invalid"):
    if not condition:
        raise CatalogRetireError("catalog_retire_" + code)


def _optional(store, filename):
    try:
        return store.read(filename)
    except FileNotFoundError:
        return None


def _update_preflight(store):
    update = _optional(store, cutover.UPDATE_RECEIPT)
    if update is None:
        return None
    _require(type(update) is dict)
    state = update.get("cutover_status")
    _require(
        state in (None, "complete", "rolled_back")
        and "recovery" not in update,
        "pending",
    )
    if state is None and update.get("status") == "passed":
        return update
    return None


def _open_catalogs(stack, store):
    if catalog_stop.PARENT not in os.listdir(store.fd):
        return None, []
    parent = catalog_stop._open(stack, store.fd, catalog_stop.PARENT)
    names = sorted(os.listdir(parent))
    _require(all(map(catalog_stop.SLOT.fullmatch, names)))
    return parent, names


def _gateway_release(stack, store, directory, names):
    if directory not in names:
        return None
    fd = catalog_stop._open(stack, store.fd, directory)
    return images._record(fd, "intent.json")["release_project"]


def _check_routed_pointer(stack, store, names):
    active = _optional(store, "active.json")
    routed = _gateway_release(stack, store, bindings.ROUTED, names)
    standby = _gateway_release(stack, store, bindings.STANDBY, names)
    if active is None:
        _require(routed is None and standby is None)
    else:
        _require(routed is not None and active["release_project"] == routed)
        _require(standby != routed)


def _check_release_leases(stack, store, names, plans):
    _check_routed_pointer(stack, store, names)
    values = catalog_stop._binding_records(stack, store, names)
    if "releases" not in names:
        _require(not values and "release-candidate.json" not in names)
        return
    parent = catalog_stop._open(stack, store.fd, "releases")
    found = set(os.listdir(parent))
    catalog_stop._routed(values, found)
    for release in found:
        _require(releases.SLOT.fullmatch(release))
        directory = catalog_stop._open(stack, parent, release)
        lease = images._record(directory, "lease.json")
        _require(lease["release_project"] == "depositar-ai-" + release)
        project = lease["catalog_project"]
        _require(
            project in plans
            and plans[project]["manifest_sha256"] == lease["manifest_sha256"]
            and Path(plans[project]["bundle_path"]).name
            == "sha256-" + lease["bundle_id"]
        )
    release_candidate = _optional(store, "release-candidate.json")
    if release_candidate is not None:
        _require(
            release_candidate["project"]
            in {"depositar-ai-" + name for name in found}
        )


def _plans(stack, parent, names):
    result = {}
    for name in names:
        work = catalog_stop._open(stack, parent, name)
        plan = images._record(work, "plan.json")
        project = catalog_stop.PREFIX + name
        _require(plan["project"] == project)
        result[project] = plan
    return result


def _check_references(stack, store, plans):
    _check_release_leases(stack, store, set(os.listdir(store.fd)), plans)
    for filename in ("index-candidate.json", "query-candidate.json"):
        value = _optional(store, filename)
        if value is not None:
            _require(value["project"] in plans)


def _donors(store, names, plans):
    result = set()
    for name in names:
        root = store.root / catalog_stop.PARENT / name
        if (root / catalog_stop.STOPPED).exists():
            with ExitStack() as stack:
                catalog_stop._read_slot(stack, store, name)
            continue
        result.update(
            vector_dependencies.unfinished_donors(
                root,
                plans[catalog_stop.PREFIX + name],
            )
        )
    return result


def _reference_reason(store, slot, update, donors):
    try:
        catalog_stop._require_unused(store, slot)
    except catalog_stop.CatalogStopError as error:
        if str(error) in REFERENCES:
            return REFERENCES[str(error)]
        raise
    if update and catalog_stop._names(update, slot.markers):
        return "preflight"
    digests = {digest for name, digest in donors if name == slot.name}
    if digests:
        with ExitStack() as stack:
            directory = private_io.open_directory(
                store.root / catalog_stop.PARENT / slot.name / "vector-cache"
            )
            stack.callback(os.close, directory)
            raw = private_io.read_file(
                directory,
                "manifest.json",
                mode=0o400,
                max_bytes=reuse.MAX_MANIFEST_BYTES,
            )
        _require(digests == {hashlib.sha256(raw).hexdigest()})
        return "vector_donor"
    return None


def _slot_status(stack, store, parent, name, plan, update, donors):
    fd = catalog_stop._open(stack, parent, name)
    stopped = catalog_stop.STOPPED
    if stopped not in os.listdir(fd):
        slot = catalog_stop.Slot(name, plan, {})
        reason = (
            _reference_reason(store, slot, update, donors) or "not_stopped"
        )
        return {"slot": name, "reason": reason}
    slot, _work = catalog_stop._read_slot(stack, store, name)
    reason = _reference_reason(store, slot, update, donors)
    instant = os.stat(stopped, dir_fd=fd, follow_symlinks=False).st_mtime_ns
    return {"slot": name, "reason": reason, "stopped_at_ns": instant}


def _selection(stack, store, parent, names, plans, update, donors):
    rows = [
        _slot_status(
            stack,
            store,
            parent,
            name,
            plans[catalog_stop.PREFIX + name],
            update,
            donors,
        )
        for name in names
    ]
    newest = sorted(
        (row for row in rows if "stopped_at_ns" in row),
        key=lambda row: (row["stopped_at_ns"], row["slot"]),
        reverse=True,
    )[:KEEP_RECENT]
    for row in newest:
        if not row["reason"]:
            row["reason"] = "recent_stopped"
    return rows


def _catalog_identity(slot, path, compose):
    plan, runtime = slot.plan, slot.runtime
    bundle = BUNDLE.fullmatch(Path(plan["bundle_path"]).name)
    revision = plan["revision"]
    _require(
        bundle is not None
        and re.fullmatch(r"[0-9a-f]{40}", revision)
        and slot.name == f"{bundle[1][:12]}-{revision[:12]}"
        and plan["work_root"] == str(path)
        and plan["data_root"] == str(path / "data")
        and plan["compose_file"] == str(path / "compose.json")
        and execution.digest_record(compose) == plan["compose_sha256"]
        and runtime["bundle_id"] == bundle[1]
        and all(
            runtime[key] == plan[key]
            for key in (
                "revision",
                "manifest_sha256",
                "compose_sha256",
                "security_material_sha256",
            )
        )
    )
    return {
        "schema_version": 1,
        "project": slot.project,
        "revision": revision,
        "bundle_id": bundle[1],
        "manifest_sha256": plan["manifest_sha256"],
        "compose_sha256": plan["compose_sha256"],
        "security_material_sha256": plan["security_material_sha256"],
        "active_changed": False,
    }


def _volume_receipt(slot, work, path):
    compose = images._record(work, "compose.json")
    catalog = _catalog_identity(slot, path, compose)
    models = set(compose["volumes"]) - {volume_policy.ALIAS}
    _require(
        len(models) <= 1 and all(map(MODEL_VOLUME_NAME.fullmatch, models))
    )
    identity = volume_policy.identity(
        catalog,
        compose=compose,
        work_root=path,
        data_root=path / "data",
        uid=os.geteuid(),
        gid=os.getegid(),
        embedding_volume=next(iter(models), None),
    )
    helper = images._record(work, "admin-image.json")["image_id"]
    _require(
        images._record(work, "volume-started.json")
        == volume_policy.started(identity, helper),
        "volume_changed",
    )
    receipt = images._record(work, "volume.json")
    expected = volume_policy.expected_receipt(
        identity, helper, receipt["metadata"]
    )
    _require(receipt == expected, "volume_changed")
    return identity, receipt


def _volume_present(docker, identity, receipt):
    volume = identity["name"]
    result = docker.call(
        ["volume", "ls", "--quiet", "--filter", "name=" + volume]
    )
    names = result.decode("ascii").splitlines()
    _require(
        len(names) == len(set(names))
        and all(map(VOLUME_NAME.fullmatch, names)),
        "volume_changed",
    )
    if volume not in names:
        return False
    actual = images._json(
        docker.call(
            [
                "volume",
                "inspect",
                "--format",
                volume_policy.INSPECT_FORMAT,
                volume,
            ]
        )
    )
    _require(
        volume_policy.inspect_metadata(actual, identity)
        == receipt["metadata"],
        "volume_changed",
    )
    return True


def _absolute(value, code="invalid"):
    _require(isinstance(value, str) and "\x00" not in value, code)
    path = Path(value)
    _require(path.anchor == "/" and ".." not in path.parts, code)
    return path


def _mount_path(value):
    """Resolve visible symlinks and keep inaccessible suffixes lexically."""
    _require(
        isinstance(value, (str, Path))
        and "\x00" not in os.fspath(value)
        and Path(value).is_absolute()
    )
    return Path(os.path.realpath(value))


def _daemon(docker):
    proof = images._json(
        docker.call(
            [
                "info",
                "--format",
                '{"id":{{json .ID}},"root":{{json .DockerRootDir}}}',
            ]
        )
    )
    return _daemon_proof(proof)


def _daemon_proof(proof):
    _require(
        type(proof) is dict
        and set(proof) <= {"id", "root"}
        and isinstance(proof.get("id"), str)
        and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", proof["id"]),
        "daemon_changed",
    )
    root = _absolute(proof.get("root"), "daemon_root_invalid")
    return {"id": proof["id"], "root": str(root)}


def _all_ids(docker):
    return runtime_docker._container_ids(
        docker.call(["ps", "--all", "--no-trunc", "--quiet"])
    )


def _root_owned(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == 0
        and not (info.st_mode & 0o022)
    )


def _planned_path(path):
    """Resolve a missing path without hiding other filesystem errors."""
    allow_missing = getattr(os.path, "ALLOW_MISSING", None)
    if allow_missing is not None:
        return Path(os.path.realpath(path, strict=allow_missing))
    try:
        path.lstat()
    except FileNotFoundError:
        return _planned_path(path.parent) / path.name
    return Path(os.path.realpath(path, strict=True))


def _bind_path(source, data_root):
    path = _absolute(source)
    try:
        return _planned_path(path)
    except OSError:
        # A non-root operator may be unable to traverse the daemon's store.
        _require(
            data_root in path.parents and _root_owned(data_root),
            "bind_unverified",
        )
        return path


def _mount_sources(rows, ids, data_root):
    _require(len(rows) == len(ids) and set(ids) == {row["id"] for row in rows})
    binds, volumes = set(), set()
    for row in rows:
        mounts = row["mounts"]
        _require(type(mounts) is list)
        for mount in mounts:
            kind = mount["Type"]
            if kind == "volume":
                name = mount.get("Name")
                _require(isinstance(name, str) and VOLUME_NAME.fullmatch(name))
                volumes.add(name)
            elif kind == "bind":
                binds.add(_bind_path(mount["Source"], data_root))
            else:
                _require(kind == "tmpfs" and mount["Source"] == "")
    return binds, volumes


def _mounted(docker, paths, volume, data_root):
    ids = _all_ids(docker)
    binds, volumes = set(), set()
    if ids:
        raw = docker.call(
            [
                "container",
                "inspect",
                "--format",
                '{"id":{{json .Id}},"mounts":{{json .Mounts}}}',
                *ids,
            ]
        )
        binds, volumes = _mount_sources(
            [images._json(line) for line in raw.splitlines()],
            ids,
            Path(data_root),
        )
    _require(set(_all_ids(docker)) == set(ids))
    return volume in volumes or any(
        source == path or source in path.parents or path in source.parents
        for source in binds
        for path in paths
    )


def _cache_manifest(cache, catalog, payloads):
    if "manifest.json" not in os.listdir(cache):
        _require(not payloads, "pending")
        return None
    raw = private_io.read_file(
        cache, "manifest.json", mode=0o400, max_bytes=reuse.MAX_MANIFEST_BYTES
    )
    manifest = strict_json(raw)
    entries = manifest["entries"]
    _require(
        manifest["schema_version"] == 1
        and manifest["source"] == catalog
        and type(entries) is list
        and 1 <= len(entries) <= reuse.MAX_RECORDS
    )
    expected = set()
    for entry in entries:
        digest = entry["record_sha256"]
        if digest is not None:
            _require(HEX.fullmatch(digest))
            expected.add(digest + ".json")
    _require(set(payloads) <= expected)
    return execution.digest_record(manifest)


def _cache_payloads(stack, work, catalog):
    if "vector-cache" not in os.listdir(work):
        return None, {}, None
    cache = catalog_stop._open(stack, work, "vector-cache")
    _require(os.fstat(cache).st_dev == os.fstat(work).st_dev)
    files = {}
    for name in os.listdir(cache):
        if CACHE_PAYLOAD.fullmatch(name) is None:
            continue
        info = os.stat(name, dir_fd=cache, follow_symlinks=False)
        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o400
        )
        files[name] = info
    return cache, files, _cache_manifest(cache, catalog, files)


@dataclass
class _Target:
    store: object
    slot: catalog_stop.Slot
    work: int
    path: Path
    lock_identity: tuple
    docker: object
    identity: dict
    receipt: dict
    cache: int | None
    payloads: dict
    cache_sha256: str | None

    @property
    def canonical(self):
        return self.store.root / catalog_stop.PARENT / self.slot.name

    def proof(self):
        directory = os.fstat(self.work)
        return {
            "device": directory.st_dev,
            "inode": directory.st_ino,
            "cache_sha256": self.cache_sha256,
            "record_sha256": execution.digest_record(
                [self.slot.plan, self.slot.runtime, self.receipt]
            ),
        }

    def verify(self, *, references=True):
        self.store.verify_lock()
        private_io.verify_directory(self.work, self.path)
        directory = private_io.open_directory(self.path / "data" / "state")
        try:
            lock = os.stat(
                "operations.lock", dir_fd=directory, follow_symlinks=False
            )
            _require(private_io.identity(lock) == self.lock_identity)
        finally:
            os.close(directory)
        if references:
            _require(
                images._record(self.work, catalog_stop.STOPPED)
                == self.slot.record()
            )
            with ExitStack() as stack:
                names, donors, update = _inventory(stack, self.store)[1:]
                _require(
                    (self.path == self.canonical) == (self.slot.name in names)
                    and _reference_reason(
                        self.store, self.slot, update, donors
                    )
                    is None,
                    "pending",
                )

    def mounted(self, archive, data_root):
        paths = {
            _mount_path(path)
            for path in (
                self.path,
                self.canonical,
                self.store.root / ARCHIVE / archive,
                self.receipt["metadata"]["mountpoint"],
            )
        }
        return _mounted(self.docker, paths, self.identity["name"], data_root)

    def require_unused(self, archive, data_root):
        _require(not self.mounted(archive, data_root), "volume_in_use")

    def ready(self):
        running, network = catalog_stop._observe(
            self.docker,
            self.slot,
            stopped=True,
        )
        return not (running or network)

    def volume(self):
        return _volume_present(self.docker, self.identity, self.receipt)

    def prune_payloads(self):
        if self.cache is not None:
            private_io.verify_directory(self.cache, self.path / "vector-cache")
        for name, expected in self.payloads.items():
            self.verify(references=False)
            named = os.stat(name, dir_fd=self.cache, follow_symlinks=False)
            _require(
                private_io.identity(named) == private_io.identity(expected)
            )
            os.unlink(name, dir_fd=self.cache)
        if self.cache is not None:
            os.fsync(self.cache)


def _require_unmounted(path):
    _require(
        not any(
            path == mount or path in mount.parents for mount, _ in _mounts()
        )
    )


def _target(stack, store, slot, work, path, docker_runner, deadline):
    _require_unmounted(path)
    try:
        lock = stack.enter_context(
            execution.operation_lock({"data": path / "data"}, recheck=True)
        )
    except BlockingIOError:
        raise catalog_stop.CatalogStopError("catalog_stop_busy") from None
    lock_identity = private_io.identity(
        (path / "data/state/operations.lock").lstat()
    )
    lock()
    canonical = store.root / catalog_stop.PARENT / slot.name
    private_io.verify_directory(work, path)
    identity, receipt = _volume_receipt(slot, work, canonical)
    catalog = {
        key: identity[key]
        for key in (
            "schema_version",
            "project",
            "revision",
            "bundle_id",
            "manifest_sha256",
            "compose_sha256",
            "security_material_sha256",
            "active_changed",
        )
    }
    cache, payloads, cache_sha256 = _cache_payloads(stack, work, catalog)
    docker = stack.enter_context(teardown._Docker(docker_runner))
    _require(deadline is None or docker.deadline <= deadline, "deadline")
    return _Target(
        store,
        slot,
        work,
        path,
        lock_identity,
        docker,
        identity,
        receipt,
        cache,
        payloads,
        cache_sha256,
    )


def _check_intent(intent):
    name, archive = intent["slot"], intent["archive"]
    _require(
        set(intent)
        == {
            "schema_version",
            "slot",
            "archive",
            "proof",
            "vector_bytes",
            "daemon",
        }
        and intent["schema_version"] == 1
        and catalog_stop.SLOT.fullmatch(name)
        and archive.startswith(name + "-")
        and re.fullmatch(r"[0-9a-f]{32}", archive[len(name) + 1 :])
        and type(intent["vector_bytes"]) is int
        and intent["vector_bytes"] >= 0
        and intent["daemon"] == _daemon_proof(intent["daemon"])
    )


def pending_slot(store):
    """Read a pending slot without repairing or mutating its receipt."""
    intent = retirement_records.read(store.fd, CATALOG_RETIREMENT)
    _check_intent(intent)
    return intent["slot"]


def _archived_slot(stack, parent, intent):
    work = catalog_stop._open(stack, parent, intent["archive"])
    slot = catalog_stop.Slot(
        intent["slot"],
        images._record(work, "plan.json"),
        images._record(work, "runtime.json"),
    )
    _require(
        catalog_stop._valid(slot)
        and images._record(work, catalog_stop.STOPPED) == slot.record()
    )
    return slot, work


def _verify_daemon(target, intent):
    _require(_daemon(target.docker) == intent["daemon"], "daemon_changed")


def _move(store, parent, archive_fd, target, intent):
    archive = intent["archive"]
    _require(archive not in os.listdir(archive_fd))
    _verify_daemon(target, intent)
    target.require_unused(archive, intent["daemon"]["root"])
    target.verify()
    private_io.verify_directory(parent, store.root / catalog_stop.PARENT)
    private_io.verify_directory(archive_fd, store.root / ARCHIVE)
    os.rename(
        intent["slot"], archive, src_dir_fd=parent, dst_dir_fd=archive_fd
    )
    target.path = store.root / ARCHIVE / archive


def _remove_volume(target, intent):
    _verify_daemon(target, intent)
    present = target.volume()
    target.require_unused(intent["archive"], intent["daemon"]["root"])
    target.verify()
    _verify_daemon(target, intent)
    if present:
        _require(target.volume(), "volume_changed")
        target.verify(references=False)
        target.docker.call(["volume", "rm", target.identity["name"]])
    _verify_daemon(target, intent)
    _require(not target.volume(), "volume_changed")


def _complete(store, parent, archive_fd, target, intent):
    _require(intent["proof"] == target.proof() and target.ready())
    _verify_daemon(target, intent)
    if target.path == target.canonical:
        _require(target.volume(), "volume_changed")
        _move(store, parent, archive_fd, target, intent)
    os.fsync(parent)
    os.fsync(archive_fd)
    _remove_volume(target, intent)
    target.require_unused(intent["archive"], intent["daemon"]["root"])
    target.verify()
    _require_unmounted(target.path)
    target.prune_payloads()
    target.verify()
    try:
        saved = retirement_records.read(
            target.work,
            "retirement.json",
            verify=target.verify,
        )
    except FileNotFoundError:
        private_io.write_json(
            target.work, "retirement.json", intent, max_bytes=MAX_BYTES
        )
    else:
        _require(saved == intent)
    os.fsync(target.work)
    target.verify()
    _require(store.read(CATALOG_RETIREMENT) == intent)
    os.unlink(CATALOG_RETIREMENT, dir_fd=store.fd)
    os.fsync(store.fd)
    return {
        "slot": intent["slot"],
        "archive": ARCHIVE + "/" + intent["archive"],
        "volume": target.identity["name"],
        "vector_cache_bytes": intent["vector_bytes"],
    }


def _resume(store, parent, intent, dry_run, docker_runner, deadline):
    with ExitStack() as stack:
        _check_intent(intent)
        name, archive = intent["slot"], intent["archive"]
        archive_fd = catalog_stop._open(stack, store.fd, ARCHIVE)
        archived = archive in os.listdir(archive_fd)
        _require(archived != (name in os.listdir(parent)), "pending")
        if archived:
            slot, work = _archived_slot(stack, archive_fd, intent)
            path = store.root / ARCHIVE / archive
        else:
            slot, work = catalog_stop._read_slot(stack, store, name)
            path = store.root / catalog_stop.PARENT / name
        target = _target(
            stack, store, slot, work, path, docker_runner, deadline
        )
        target.verify()
        if dry_run:
            _require(intent["proof"] == target.proof() and target.ready())
            _verify_daemon(target, intent)
            present = target.volume()
            _require(present or archived, "volume_changed")
            target.require_unused(archive, intent["daemon"]["root"])
            return {
                "slot": name,
                "volume": target.identity["name"],
                "resume": True,
            }
        os.fsync(store.fd)
        return _complete(store, parent, archive_fd, target, intent)


def _archive(stack, store, parent):
    store.verify_lock()
    exists = ARCHIVE in os.listdir(store.fd)
    fd = private_io.open_child_directory(store.fd, ARCHIVE, create=not exists)
    stack.callback(os.close, fd)
    _require(os.fstat(parent).st_dev == os.fstat(fd).st_dev)
    return fd


def _one(store, parent, row, dry_run, docker_runner, deadline):
    with ExitStack() as stack:
        name = row["slot"]
        slot, work = catalog_stop._read_slot(stack, store, name)
        target = _target(
            stack,
            store,
            slot,
            work,
            store.root / catalog_stop.PARENT / name,
            docker_runner,
            deadline,
        )
        if not target.ready():
            row["reason"] = "runtime_remaining"
            return None
        daemon = _daemon(target.docker)
        archive_name = name + "-" + uuid4().hex
        _require(target.volume(), "volume_changed")
        if target.mounted(archive_name, daemon["root"]):
            row["reason"] = "volume_in_use"
            return None
        target.verify()
        size = sum(info.st_blocks * 512 for info in target.payloads.values())
        if dry_run:
            return {
                "slot": name,
                "volume": target.identity["name"],
                "vector_cache_bytes": size,
            }
        archive_fd = _archive(stack, store, parent)
        intent = {
            "schema_version": 1,
            "slot": name,
            "archive": archive_name,
            "proof": target.proof(),
            "vector_bytes": size,
            "daemon": daemon,
        }
        target.verify()
        _verify_daemon(target, intent)
        target.verify(references=False)
        _require_budget(deadline)
        _require(monotonic() < target.docker.deadline)
        store.write(CATALOG_RETIREMENT, intent)
        return _complete(store, parent, archive_fd, target, intent)


def _inventory(stack, store):
    names = unmanaged_state_names(store)
    _require(
        bindings.JOURNAL not in names and not started_receipts(store),
        "pending",
    )
    update = _update_preflight(store)
    parent, names = _open_catalogs(stack, store)
    plans = _plans(stack, parent, names)
    _check_references(stack, store, plans)
    return parent, names, _donors(store, names, plans), update


def retire(
    config,
    store,
    *,
    dry_run=False,
    docker_runner=None,
    limit=None,
    deadline=None,
):
    """Retire each stopped, unreferenced slot as its own transaction."""
    try:
        return _retire(config, store, dry_run, docker_runner, limit, deadline)
    except (
        CatalogRetireError,
        catalog_stop.CatalogStopError,
        ProductStateError,
    ):
        raise
    except (RuntimeError, *catalog_stop._LOCAL_ERRORS):
        raise CatalogRetireError("catalog_retire_invalid") from None


def _require_budget(deadline):
    _require(
        deadline is None or monotonic() + teardown.DOCKER_SECONDS <= deadline,
        "deadline",
    )


def _retire(config, store, dry_run, docker_runner, limit, deadline):
    _require_budget(deadline)
    done = []
    rows = []
    with ExitStack() as stack:
        catalog_stop._admit(config, store)
        store.verify_lock()
        parent, names, donors, update = _inventory(stack, store)
        if CATALOG_RETIREMENT in os.listdir(store.fd):
            intent = retirement_records.read(
                store.fd,
                CATALOG_RETIREMENT,
                verify=None if dry_run else store.verify_lock,
            )
            done.append(
                _resume(
                    store, parent, intent, dry_run, docker_runner, deadline
                )
            )
            names = [name for name in names if name != intent["slot"]]
        plans = _plans(stack, parent, names)
        rows = _selection(stack, store, parent, names, plans, update, donors)
        for row in rows:
            if row["reason"] or (limit is not None and len(done) >= limit):
                continue
            result = _one(store, parent, row, dry_run, docker_runner, deadline)
            if result is not None:
                done.append(result)
    return {
        "schema_version": 1,
        "status": "catalog_retirement_planned"
        if dry_run
        else "catalogs_retired",
        "keep_recent_stopped": KEEP_RECENT,
        "active_changed": False,
        "kept": [row for row in rows if row["reason"]],
        "would_retire" if dry_run else "retired": done,
    }
