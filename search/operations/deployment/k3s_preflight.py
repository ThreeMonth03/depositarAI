"""Read-only admission for an isolated k3s deployment on the storage node."""

import argparse
import json
import os
import re
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from search.operations.deployment import (
    k3s_certificates,
    k3s_refresh_record,
    k3s_tls,
)
from search.operations.deployment.k3s_affinity import check_affinity
from search.operations.shared import persistent_usage, private_io
from search.operations.shared.gpu_identity import GPU_UUID
from search.operations.shared.paths import paths_overlap
from search.serialization import strict_json

HARD_LIMIT = persistent_usage.MODEL_CACHE_BYTES
MAX_AGE = 120
MAX_INPUT = 4 * 1024**2
RUNTIMES = ("kubernetes", "docker", "host")
REFRESH_SLOT_REFUSAL = "k3s_release_refresh_slot_mismatch"


@dataclass(frozen=True)
class Space:
    bytes: int
    inodes: int


@dataclass(frozen=True)
class Copy:
    space: Space
    count: int


def project(retained, copies, free, quota):
    """Count peak copies and preserve the model I/O free-space floor."""
    required = Space(
        sum(copy.space.bytes * copy.count for copy in copies),
        sum(copy.space.inodes * copy.count for copy in copies),
    )
    peak = retained + required.bytes
    return {
        "projected_bytes": peak,
        "limit_bytes": HARD_LIMIT,
        "transfer_bytes": required.bytes,
        "transfer_inodes": required.inodes,
        "warning": 100 * peak > 80 * HARD_LIMIT,
        "code": capacity_code(peak, required, free, quota),
    }


def capacity_code(peak, required, free, quota):
    if peak > HARD_LIMIT:
        return "model_cache_budget_exceeded"
    if 100 * peak > 95 * HARD_LIMIT:
        return "model_cache_headroom_exceeded"
    if (
        required.bytes + persistent_usage.MODEL_SPACE_RESERVE_BYTES
        > free.bytes
    ):
        return "model_cache_free_space_insufficient"
    if required.inodes > free.inodes:
        return "model_cache_free_inodes_insufficient"
    if quota["bytes"] is not None and required.bytes > quota["bytes"]:
        return "model_cache_byte_quota_exceeded"
    if quota["inodes"] is not None and required.inodes > quota["inodes"]:
        return "model_cache_inode_quota_exceeded"
    return "ok"


def _record(row, *fields):
    if type(row) is not dict or set(row) != set(fields):
        raise ValueError("invalid record")
    return row


def _integer(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("invalid integer")
    return value


def _name(value):
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 255
        or not value.isprintable()
        or value.strip() != value
    ):
        raise ValueError("invalid identity")
    return value


def _path(value):
    path = Path(_name(value))
    if (
        not path.is_absolute()
        or path.anchor != "/"
        or ".." in path.parts
        or str(path) != value
    ):
        raise ValueError("noncanonical path")
    return path


def _uuid(value):
    if not GPU_UUID.fullmatch(_name(value)):
        raise ValueError("invalid GPU UUID")
    return value.lower()


def _list(values, convert, *, minimum=0, maximum=4096):
    if type(values) is not list or not minimum <= len(values) <= maximum:
        raise ValueError("invalid list")
    return [convert(value) for value in values]


def _copy(value):
    row = _record(value, "bytes", "inodes", "count")
    space = Space(_integer(row["bytes"]), _integer(row["inodes"]))
    count = _integer(row["count"])
    if not space.bytes or not space.inodes or not 1 <= count <= 64:
        raise ValueError("invalid peak copy")
    return Copy(space, count)


def _owner(row, resources):
    row = _record(row, "id", "workload", "team", "gpu_uuids", "mounts")
    identifier = _name(row["id"])
    workload = _name(row["workload"])
    team = _name(row["team"])
    gpus = set(_list(row["gpu_uuids"], _uuid, maximum=64))
    mounts = _list(row["mounts"], _path, maximum=512)
    protected_gpus, protected_paths = resources
    return {
        "id": identifier,
        "workload": workload,
        "team": team,
        "gpu_uuids": sorted(gpus & protected_gpus),
        "mounts": sorted(
            str(source)
            for source in set(mounts)
            if any(paths_overlap(source, target) for target in protected_paths)
        ),
    }


def conflicts(inventory, resources, *, observed_at):
    """Consume one administrator-reviewed inventory per runtime."""
    _record(inventory, *RUNTIMES)
    owners = []
    for runtime in RUNTIMES:
        review = _record(
            inventory[runtime], "complete", "observed_at", "workloads"
        )
        if review["complete"] is not True:
            raise ValueError("incomplete inventory")
        _fresh(review["observed_at"], observed_at)
        rows = _list(review["workloads"], lambda row: _owner(row, resources))
        if len(rows) != len({row["id"] for row in rows}):
            raise ValueError("duplicate owner")
        owners.extend(
            {"runtime": runtime, **row}
            for row in rows
            if row["gpu_uuids"] or row["mounts"]
        )
    return owners


def _fresh(observed_at, now):
    if not 0 <= now - _integer(observed_at) <= MAX_AGE:
        raise ValueError("stale evidence")


def _quota_remaining(quota, now):
    _record(quota, "observed_at", "user", "group", "project")
    _fresh(quota["observed_at"], now)
    available = {"bytes": [], "inodes": []}
    for scope in ("user", "group", "project"):
        row = _record(quota[scope], "bytes", "inodes")
        for dimension, readings in available.items():
            values = _record(row[dimension], "used", "soft", "hard")
            used = _integer(values["used"])
            limits = [
                _integer(values[key])
                for key in ("soft", "hard")
                if values[key] is not None
            ]
            if limits:
                readings.append(max(0, min(limits) - used))
    return {
        key: min(values, default=None) for key, values in available.items()
    }


def _space(cache, now):
    _record(
        cache,
        "root",
        "device",
        "inode",
        "writer_uid",
        "writer_gid",
        "other_bytes",
        "copies",
        "quota",
    )
    root = _path(cache["root"])
    remaining = _quota_remaining(cache["quota"], now)
    copies = _list(cache["copies"], _copy, maximum=64)
    # Writes occur as this identity on the target filesystem. The administrator
    # must include the effective user, group and project quota in the evidence.
    if not _integer(cache["writer_uid"]) or not _integer(cache["writer_gid"]):
        raise ValueError("invalid writer")
    identity = (_integer(cache["device"]), _integer(cache["inode"]))
    retained, free = measure(root, identity)
    return project(
        retained + _integer(cache["other_bytes"]), copies, free, remaining
    )


def measure(root, identity):
    from search.operations.model_integrity import bounded_model_io

    def scan():
        with persistent_usage._usage_directory(root) as fd:
            info = os.fstat(fd)
            volume = os.fstatvfs(fd)
            if (
                (info.st_dev, info.st_ino) != identity
                or volume.f_flag & os.ST_RDONLY
                or volume.f_frsize <= 0
                or volume.f_files <= 0
                or volume.f_bavail < 0
                or volume.f_favail < 0
            ):
                raise ValueError("filesystem unavailable")
            use = max(
                persistent_usage.directory_bytes(fd),
                persistent_usage.directory_bytes(fd, allocated=True),
            )
            return use, volume.f_bavail * volume.f_frsize, volume.f_favail

    used, available, inodes = bounded_model_io(scan, timeout=5)
    return used, Space(available, inodes)


def evaluate(evidence, *, now):
    """Return a publishable status and a separate private owner list."""
    owners = []
    capacity = None
    try:
        _record(evidence, "version", "gpus", "roots", "cache", "inventory")
        if _integer(evidence["version"]) != 1:
            raise ValueError("unsupported version")
        gpus = set(_list(evidence["gpus"], _uuid, minimum=4, maximum=64))
        roots = set(_list(evidence["roots"], _path, minimum=1, maximum=64))
        if len(gpus) != len(evidence["gpus"]) or len(gpus) < 4:
            raise ValueError("incomplete GPU scope")
        if _path(evidence["cache"]["root"]) not in roots or Path("/") in roots:
            raise ValueError("invalid storage scope")
        owners = conflicts(
            evidence["inventory"], (gpus, roots), observed_at=now
        )
        capacity = _space(evidence["cache"], now)
        code = "resource_owner_conflict" if owners else capacity["code"]
    except (
        KeyError,
        OSError,
        TypeError,
        ValueError,
        RecursionError,
        OverflowError,
    ):
        code = "preflight_evidence_incomplete"
    return {
        "status": "ready" if code == "ok" else "blocked",
        "code": code,
        "capacity": capacity,
    }, owners


def evaluate_cpu_storage(evidence, *, now):
    """Check disjoint rehearsal roots against fresh mount inventories."""
    owners = []
    try:
        _record(evidence, "version", "roots", "inventory")
        if _integer(evidence["version"]) != 1:
            raise ValueError("unsupported version")
        roots = _list(evidence["roots"], _path, minimum=1, maximum=64)
        for index, root in enumerate(roots):
            if root == Path("/") or any(
                paths_overlap(root, other) for other in roots[:index]
            ):
                raise ValueError("overlapping storage roots")
        owners = conflicts(
            evidence["inventory"], (set(), roots), observed_at=now
        )
        code = "resource_owner_conflict" if owners else "ok"
    except (KeyError, TypeError, ValueError, RecursionError):
        code = "preflight_evidence_incomplete"
    return {
        "status": "ready" if code == "ok" else "blocked",
        "code": code,
    }, owners


def _private_fd(path, flags):
    with persistent_usage._usage_directory(path.parent) as parent:
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("private directory required")
        return os.open(
            path.name,
            flags | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=parent,
        )


def read_evidence(path):
    with os.fdopen(_private_fd(path, os.O_RDONLY), "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("private evidence required")
        data = source.read(MAX_INPUT + 1)
        if len(data) > MAX_INPUT:
            raise ValueError("inventory too large")
        return strict_json(data)


def write_refusal(path, owners):
    with os.fdopen(
        _private_fd(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w"
    ) as report:
        json.dump(
            {"code": "resource_owner_conflict", "owners": owners}, report
        )
        report.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, nargs="?")
    parser.add_argument("--private-refusal", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--cpu-storage", action="store_true")
    modes.add_argument("--release-tls", action="store_true")
    modes.add_argument(
        "--active-refresh-slot",
        type=Path,
        metavar="REFRESH_ROOT",
        help="read the committed active slot from the refresh root",
    )
    parser.add_argument(
        "--refresh-root",
        type=Path,
        help="check the rendered and live Service slots during release",
    )
    parser.add_argument("--kubeconfig", type=Path)
    parser.add_argument("--namespace")
    modes.add_argument(
        "--pod-affinity",
        action="store_true",
        help="check the local k3s Pod CPU boundary before shadow deployment",
    )
    parser.add_argument("--runtime-endpoint")
    parser.add_argument("--runtime-namespace")
    parser.add_argument("--pod-cgroup", type=Path, action="append")
    args = parser.parse_args(argv)
    if args.release_tls:
        return release_tls_preflight(parser, args)
    if any(
        value is not None
        for value in (args.kubeconfig, args.namespace, args.refresh_root)
    ):
        parser.error(
            "--kubeconfig, --namespace and --refresh-root "
            "require --release-tls"
        )
    if args.active_refresh_slot is not None:
        return active_slot_preflight(parser, args)
    if args.pod_affinity:
        if args.evidence or args.private_refusal:
            parser.error("--pod-affinity takes no evidence or refusal file")
        if not all(
            (args.runtime_endpoint, args.runtime_namespace, args.pod_cgroup)
        ):
            parser.error(
                "--pod-affinity requires --runtime-endpoint, "
                "--runtime-namespace and --pod-cgroup"
            )
        code = check_affinity(
            args.runtime_endpoint, args.runtime_namespace, args.pod_cgroup
        )
        print(
            json.dumps(
                {
                    "status": "ready" if code == "ok" else "blocked",
                    "code": code,
                }
            )
        )
        return int(code != "ok")

    if not args.evidence or not args.private_refusal:
        parser.error("evidence and --private-refusal are required")
    return storage_preflight(args)


def _active_refresh_slot(root):
    try:
        fd = private_io.open_directory(root)
        try:
            state = k3s_refresh_record.read_record(fd)
        finally:
            os.close(fd)
        if "pending" not in state:
            slot = state["active"]["slot"]
            if re.fullmatch(r"seed|[0-9a-f]{16}", slot):
                return slot
    except (KeyError, OSError, RecursionError, TypeError, ValueError):
        return None
    return None


def _slot_refusal():
    return {"status": "blocked", "code": REFRESH_SLOT_REFUSAL}


def active_slot_preflight(parser, args):
    if args.evidence or args.private_refusal:
        parser.error("--active-refresh-slot takes only the refresh root")
    slot = _active_refresh_slot(args.active_refresh_slot)
    report = (
        _slot_refusal()
        if slot is None
        else {"status": "ready", "code": "ok", "slot": slot}
    )
    print(json.dumps(report))
    return int(slot is None)


def _refresh_slot_matches(workloads, root, get_resource):
    slot = _active_refresh_slot(root)
    if slot is None:
        return False
    api, label = k3s_refresh_record.API, k3s_refresh_record.SLOT
    try:
        [candidate] = [
            row
            for row in workloads
            if row["kind"] == "Service" and row["metadata"]["name"] == api
        ]
        if candidate["spec"]["selector"][label] != slot:
            return False
        live = get_resource("service", api)
        return live["spec"]["selector"][label] == slot
    except (
        KeyError,
        OSError,
        RecursionError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ):
        return False


def release_tls_preflight(parser, args):
    """Check release certificate references and the slot on refresh sites."""
    if not all((args.evidence, args.kubeconfig, args.namespace)):
        parser.error(
            "--release-tls requires rendered YAML, kubeconfig and namespace"
        )
    if args.private_refusal is not None:
        parser.error("--release-tls does not take --private-refusal")

    def get_resource(kind, name):
        result = subprocess.run(
            [
                "kubectl",
                "--kubeconfig",
                str(args.kubeconfig),
                "--namespace",
                args.namespace,
                "get",
                kind,
                name,
                "-o",
                "json",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=True,
        )
        return strict_json(result.stdout)

    try:
        workloads = read_release_workloads(args.evidence, args.namespace)
        if args.refresh_root is not None and not _refresh_slot_matches(
            workloads, args.refresh_root, get_resource
        ):
            report = _slot_refusal()
        else:
            report = k3s_certificates.inspect(
                workloads, lambda name: get_resource("secret", name)
            )
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        report = {"status": "blocked", "code": "k3s_tls_release_input_invalid"}
    print(json.dumps(report))
    return int(report["status"] == "blocked")


def read_release_workloads(path, namespace):
    return release_workloads(k3s_tls.read_bounded(path, MAX_INPUT), namespace)


def release_workloads(manifest, namespace):
    # Only release rendering needs YAML. The refresh service uses the stdlib.
    try:
        import yaml
    except ImportError:
        raise ValueError("k3s_tls_yaml_unavailable") from None
    try:
        workloads = [
            document
            for document in yaml.safe_load_all(manifest)
            if document is not None
        ]
    except yaml.YAMLError:
        raise ValueError("k3s_tls_release_input_invalid") from None
    if not workloads or any(
        row["metadata"].get("namespace", namespace) != namespace
        for row in workloads
    ):
        raise ValueError("k3s_tls_release_input_invalid")
    return workloads


def storage_preflight(args):
    try:
        evidence = read_evidence(args.evidence.absolute())
        check = evaluate_cpu_storage if args.cpu_storage else evaluate
        status, owners = check(evidence, now=int(time.time()))
        if owners:
            write_refusal(args.private_refusal.absolute(), owners)
    except (OSError, ValueError, RecursionError):
        status = {"status": "blocked", "code": "private_evidence_unavailable"}
    print(json.dumps(status))
    return 0 if status["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
