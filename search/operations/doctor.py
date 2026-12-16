"""Bounded, read-only product preflight; never install, pull, or repair.

Diagnostic codes are fixed. Command output, credentials, environment values,
model contents, and host filesystem paths never enter the returned report. The
Docker visibility probe uses only reviewed existing directories, no GPU, no
network, a read-only container and mounts, and an already-local pinned image.
"""

from __future__ import annotations

from functools import partial
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess

from .shared import network_pool, persistent_usage
from .config import (
    ProductConfig,
    ROOT,
    validate_config,
    validate_gpu_inventory,
)
from .shared.source_identity import (
    SOURCE_PATHS as SOURCE_PATHS,
    require_clean_revision,
)


PROBE_IMAGE = (
    "python:3.13.18-slim-bookworm@sha256:"
    "f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3"
)
MAX_COMMAND_OUTPUT = 64 * 1024
MAX_MANIFEST_BYTES = 128 * 1024
USAGE_TIMEOUT_SECONDS = 5
_NETWORK_FILESYSTEMS = frozenset(
    {
        "afs",
        "ceph",
        "cifs",
        "fuse.ceph-fuse",
        "fuse.glusterfs",
        "fuse.sshfs",
        "glusterfs",
        "lustre",
        "nfs",
        "nfs4",
        "smb3",
        "smbfs",
    }
)


def subprocess_runner(argv, *, timeout):
    """No shell, stdin, daemon changes or command-supplied environment."""
    return subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )


def _command(runner, argv, timeout=15) -> str:
    result = runner(argv, timeout=timeout)
    if (
        result.returncode != 0
        or type(result.stdout) is not str
        or len(result.stdout.encode("utf-8")) > MAX_COMMAND_OUTPUT
    ):
        raise ValueError("command_failed")
    return result.stdout.strip()


def _file_info(path: Path, *, size=None):
    # Do not follow an attacker-controlled ancestor or read device/FIFO files.
    if path.resolve() != path:
        raise ValueError("model_path_unsafe")
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid not in {0, os.geteuid()}
        or info.st_mode & 0o022
        or not 0 < info.st_size <= 32 * 1024**3
        or (size is not None and info.st_size != size)
    ):
        raise ValueError("model_file_unsafe")
    return info


def _ollama_files(directory: Path, pins: dict[str, str]) -> dict:
    """Hash small pinned manifests; check all referenced artifacts and
    sizes.
    """
    from search.catalog import embedding
    from search.operations.models.preparation import (
        embedding_manifest_paths,
        verified_bytes,
    )
    from search.serialization import strict_json

    files = {}
    for model, expected in pins.items():
        paths = embedding_manifest_paths(model)
        if model != embedding.MODEL:
            paths = paths[:1]
        for relative in paths:
            manifest = directory / relative
            info = _file_info(manifest)
            if info.st_size > MAX_MANIFEST_BYTES:
                raise ValueError("model_manifest_size")
            raw = verified_bytes(
                manifest, expected, max_bytes=MAX_MANIFEST_BYTES
            )
            files[relative] = {"sha256": expected, "bytes": info.st_size}
        value = strict_json(raw)
        if (
            type(value) is not dict
            or type(value.get("schemaVersion")) is not int
            or value["schemaVersion"] != 2
            or type(value.get("config")) is not dict
            or type(value.get("layers")) is not list
            or not 1 <= len(value["layers"]) <= 16
        ):
            raise ValueError("model_manifest_schema")
        for descriptor in [value["config"], *value["layers"]]:
            if type(descriptor) is not dict:
                raise ValueError("model_descriptor_invalid")
            digest, count = descriptor.get("digest"), descriptor.get("size")
            if (
                type(digest) is not str
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                or type(count) is not int
                or not 0 < count <= 32 * 1024**3
            ):
                raise ValueError("model_descriptor_invalid")
            name = "blobs/" + digest.replace(":", "-")
            record = {"sha256": digest[7:], "bytes": count}
            if name in files and files[name] != record:
                raise ValueError("model_descriptor_conflict")
            _file_info(directory / name, size=count)
            files[name] = record
    return files


def _api_models(directory: Path, deep: bool) -> None:
    from search.operations.models.preparation import checked_file, plan

    # Production pin authority remains the adapters used by the existing
    # helper.
    files = plan(directory)
    for relative, item in files.items():
        _file_info(directory / relative, size=item["bytes"])
        if deep:
            checked_file(directory / relative, item["sha256"], item["bytes"])


def _embedding_model(directory: Path, deep: bool) -> None:
    from search.catalog.embedding import MODEL, MODEL_DIGEST
    from search.operations.models.preparation import checked_file

    files = _ollama_files(directory, {MODEL: MODEL_DIGEST})
    if deep:
        for relative, item in files.items():
            checked_file(directory / relative, item["sha256"], item["bytes"])


def _reranker_model(directory: Path, deep: bool) -> None:
    from search.operations.models.preparation import checked_file
    from search.reranker.model import MODEL_HASHES

    for name, expected in MODEL_HASHES.items():
        path = directory / name
        info = _file_info(path)
        if name != "model.safetensors":
            if info.st_size > 32 * 1024**2:
                raise ValueError("reranker_config_size")
            checked_file(path, expected, info.st_size)
        elif deep:
            checked_file(path, expected, info.st_size)


def _hardware_gpus(raw: str, config: ProductConfig) -> list[dict]:
    inventory, records = [], []
    roles = {
        config.gpus.scope: "scope",
        config.gpus.planner[0]: "planner",
        config.gpus.planner[1]: "planner",
        config.gpus.reranker: "reranker",
    }
    for line in raw.splitlines():
        if not line.strip():
            continue
        fields = [part.strip() for part in line.split(",")]
        if (
            len(fields) != 5
            or not fields[3].isdigit()
            or not 0 < int(fields[3]) <= 1024 * 1024
            or re.fullmatch(r"[A-Za-z0-9 ._+()-]{1,100}", fields[2]) is None
            or re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", fields[4]) is None
        ):
            raise ValueError("gpu_hardware_invalid")
        identifier = "GPU-" + fields[0][4:].lower()
        inventory.append(f"{fields[0]},{fields[1]}")
        records.append(
            {
                "uuid": identifier,
                "index": int(fields[1]),
                "name": fields[2],
                "memory_mib": int(fields[3]),
                "driver_version": fields[4],
                "role": roles.get(identifier, "unassigned"),
            }
        )
    validate_gpu_inventory(config, "\n".join(inventory))
    return records


def _storage(runner, path: Path, *, writable: bool) -> dict:
    if not os.access(path, os.R_OK | os.X_OK | (os.W_OK if writable else 0)):
        raise ValueError("storage_not_accessible")
    raw = _command(
        runner,
        [
            "findmnt",
            "--json",
            "--target",
            str(path),
            "--output",
            "FSTYPE,OPTIONS",
        ],
    )
    value = json.loads(raw)
    mounts = value.get("filesystems")
    if type(mounts) is not list or len(mounts) != 1:
        raise ValueError("storage_mount_unknown")
    filesystem, options = mounts[0].get("fstype"), mounts[0].get("options")
    if (
        type(filesystem) is not str
        or re.fullmatch(r"[A-Za-z0-9._+-]{1,32}", filesystem) is None
        or type(options) is not str
        or (writable and "rw" not in options.split(","))
    ):
        raise ValueError("storage_mount_unavailable")
    capacity = os.statvfs(path)
    return {
        "filesystem": filesystem,
        "available_bytes": capacity.f_bavail * capacity.f_frsize,
    }


def _probe(runner, path: Path, uid: int) -> None:
    _command(
        runner,
        [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--user",
            f"{uid}:{os.getegid()}",
            "--memory=128m",
            "--cpus=1",
            "--pids-limit=32",
            "--env",
            "NVIDIA_VISIBLE_DEVICES=void",
            "--mount",
            f"type=bind,source={path},target=/probe,readonly",
            PROBE_IMAGE,
            "python",
            "-B",
            "-c",
            "import os; assert os.path.isdir('/probe'); os.listdir('/probe')",
        ],
        timeout=30,
    )


def _check(report, name, action, success="ok"):
    """Record one prerequisite check using fixed public diagnostic codes."""
    try:
        action()
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ):
        report["checks"].append(
            {"name": name, "status": "blocked", "code": f"{name}_failed"}
        )
        return False
    report["checks"].append({"name": name, "status": "ok", "code": success})
    return True


def _network_capacity(report, config, runner):
    def docker_call(args):
        return _command(runner, ["docker", *args])

    try:
        network_pool.require_local_daemon(docker_call)
        pools = network_pool.capacity(
            docker_call, reserved=network_pool.ingress_reservations(config)
        )
    except network_pool.NetworkPoolError as error:
        report["checks"].append(
            {"name": "network_pools", "status": "warning", "code": str(error)}
        )
        return
    report["network_pools"] = pools
    needed = network_pool.initial_dynamic_bridge_count()
    for name, capacity in pools.items():
        low = capacity["remaining"] < needed
        report["checks"].append(
            {
                "name": name + "_network_pool",
                "status": "warning" if low else "ok",
                "code": "network_pool_low_capacity" if low else "ok",
            }
        )


def _runtime_checks(report, config, repo_root, runner):
    """Check source and host capabilities, returning Docker availability."""

    def source():
        report["source_revision"] = require_clean_revision(
            repo_root, runner=runner
        )

    _check(report, "source", source)

    def docker():
        server = json.loads(
            _command(
                runner, ["docker", "version", "--format", "{{json .Server}}"]
            )
        )
        if type(server) is not dict or type(server.get("Version")) is not str:
            raise ValueError("docker_server_missing")

    docker_ok = _check(report, "docker", docker)

    def nvidia_runtime():
        runtimes = json.loads(
            _command(
                runner, ["docker", "info", "--format", "{{json .Runtimes}}"]
            )
        )
        if (
            type(runtimes) is not dict
            or type(runtimes.get("nvidia")) is not dict
        ):
            raise ValueError("nvidia_runtime_missing")

    if docker_ok:
        _network_capacity(report, config, runner)
        _check(
            report,
            "nvidia_runtime",
            nvidia_runtime,
            "registered_not_exercised",
        )

    def compose():
        version = _command(runner, ["docker", "compose", "version", "--short"])
        match = re.fullmatch(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)", version)
        if match is None or tuple(map(int, match.groups())) < (2, 38, 0):
            raise ValueError("compose_version_unsupported")

    _check(report, "compose", compose)

    def gpu():
        raw = _command(
            runner,
            [
                "nvidia-smi",
                "--query-gpu=uuid,index,name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
        )
        report["hardware"]["gpus"] = _hardware_gpus(raw, config)

    _check(report, "gpus", gpu)
    return docker_ok


def _check_host_storage(report, runner, name, path, *, writable):
    details = {}

    def storage():
        details.update(_storage(runner, path, writable=writable))

    if _check(report, name, storage):
        result = report["checks"][-1]
        result["storage"] = details
        if (
            name == "state_storage"
            and details["filesystem"] in _NETWORK_FILESYSTEMS
        ):
            result.update(
                status="warning",
                code="state_storage_network_filesystem",
                message=(
                    "See the state storage trust requirements at "
                    "https://github.com/ThreeMonth03/depositarAI/blob/main/"
                    "docs/guide/operations.md#state-storage-trust"
                ),
            )


def _storage_checks(report, config, runner, uid, docker_ok):
    """Check host storage and conditional container visibility."""
    # Never mount a broad ancestor just because state has not been initialized.
    models = [
        (f"{role}_model_storage", path, False)
        for role, path in config.model_roots().items()
    ]
    roots = [
        *models,
        (
            "state_storage",
            config.state_root
            if config.state_root.exists()
            else config.state_root.parent,
            True,
        ),
    ]
    for name, path, writable in roots:
        _check_host_storage(report, runner, name, path, writable=writable)
    if docker_ok:

        def probe_image():
            identifier = _command(
                runner,
                [
                    "docker",
                    "image",
                    "inspect",
                    PROBE_IMAGE,
                    "--format",
                    "{{.Id}}",
                ],
            )
            if re.fullmatch(r"sha256:[0-9a-f]{64}", identifier) is None:
                raise ValueError("probe_image_invalid")

        image_ok = _check(report, "storage_probe_image", probe_image)
        if image_ok:
            probe_roots = models
            if config.state_root.exists():
                probe_roots.append(("state_storage", config.state_root, True))
            for name, path, _writable in probe_roots:
                _check(
                    report,
                    f"{name}_docker",
                    lambda path=path: _probe(runner, path, uid),
                )


def _persistent_stores(config):
    from search.operations.deployment import session_store
    from search.trace.limits import TraceLimits

    usage = persistent_usage
    allocated = {"allocated": True}
    stores = {
        "operation_receipts": (
            config.state_root,
            usage.RECEIPT_BYTES,
            {"select": usage.operation_receipt_entry},
        ),
        "session_redis": (
            config.state_root / session_store.DIRECTORY / "data",
            usage.SESSION_REDIS_BYTES,
            allocated,
        ),
        "retired_state": (
            config.state_root / "retired",
            usage.RETIRED_BYTES,
            allocated,
        ),
    }
    if config.trace_directory is not None:
        stores["traces"] = (
            config.trace_directory,
            TraceLimits().max_total_bytes,
            {},
        )
    cache_root = _model_cache_root(config)
    if cache_root is not None:
        stores["model_cache"] = (
            cache_root,
            usage.MODEL_CACHE_BYTES,
            {"select": usage.model_generation_entry, **allocated},
        )
    entry = config.native_public_entry
    if entry is not None and entry.state_root is not None:
        stores.update(_entry_stores(entry.state_root))
    return stores


def _usage_scans(config):
    scans = {
        name: (limit, partial(persistent_usage.path_bytes, path, **options))
        for name, (path, limit, options) in _persistent_stores(config).items()
    }
    entry = config.native_public_entry
    if entry is not None and entry.state_root is not None:
        scans["challenge"] = (
            persistent_usage.CHALLENGE_BYTES,
            partial(
                persistent_usage.challenge_bytes,
                entry.state_root / "public-entry" / "antibot-data",
            ),
        )
    if config.model_volume is not None:
        from . import model_volume

        scans["model_cache"] = (
            persistent_usage.MODEL_CACHE_BYTES,
            partial(model_volume.disk_usage, config.model_volume),
        )
    return scans


def _model_cache_root(config):
    roots = config.model_roots()
    if not roots:
        return None
    generation = roots["api"].parent
    if persistent_usage.MODEL_GENERATION.fullmatch(generation.name) and all(
        path == generation / role for role, path in roots.items()
    ):
        return generation.parent
    return None


def _entry_stores(root):
    usage = persistent_usage
    entry = root / "public-entry"
    allocated = {"allocated": True}
    return {
        "quota_redis": (entry / "redis-data", usage.QUOTA_BYTES, allocated),
        "public_entry_versions": (
            entry / "versions",
            usage.ENTRY_HISTORY_BYTES,
            allocated,
        ),
        "public_entry_staging": (
            root,
            usage.ENTRY_STAGING_BYTES,
            {
                "select": lambda name: name.startswith(
                    ".public-entry-staging-"
                ),
                **allocated,
            },
        ),
        "public_entry_modes": (
            root / "public-entry-mode",
            usage.MODE_HISTORY_BYTES,
            allocated,
        ),
        "public_entry_mode_staging": (
            root,
            usage.MODE_HISTORY_BYTES,
            {
                "select": lambda name: name.startswith(".entry-mode-"),
                **allocated,
            },
        ),
    }


def _usage_unavailable(limit):
    return {
        "status": "blocked",
        "code": "persistent_usage_unavailable",
        "used_bytes": None,
        "limit_bytes": limit,
        "remaining_ratio": None,
    }


def _persistent_store_status(name, limit, scan):
    from .model_integrity import bounded_model_io

    try:
        used = bounded_model_io(scan, timeout=USAGE_TIMEOUT_SECONDS)
    except (OSError, ValueError):
        return _usage_unavailable(limit)
    status, code = "ok", "ok"
    if 100 * used > 95 * limit:
        status, code = "blocked", "persistent_usage_critical"
    elif (
        name == "challenge"
        and persistent_usage.challenge_next_allocation(used) > limit
    ):
        status, code = "warning", "persistent_usage_next_allocation"
    elif 100 * used > 80 * limit:
        status, code = "warning", "persistent_usage_high"
    return {
        "status": status,
        "code": code,
        "used_bytes": used,
        "limit_bytes": limit,
        "remaining_ratio": round(max(0, limit - used) / limit, 4),
    }


def _persistent_storage(report, config):
    usage = {
        name: _persistent_store_status(name, *store)
        for name, store in _usage_scans(config).items()
    }
    severity = {"ok": 0, "warning": 1, "blocked": 2}
    summary = max(
        usage.values(),
        key=lambda row: (
            severity[row["status"]],
            row["code"] == "persistent_usage_unavailable",
        ),
    )
    report["checks"].append(
        {
            "name": "persistent_usage",
            "status": summary["status"],
            "code": summary["code"],
            "usage": usage,
        }
    )


def _tls_checks(report, config, vm_tls_dir, vm_local_tls_dir):
    from search.operations.deployment import tls_expiry

    rows = tls_expiry.product_expiry(
        config, vm_tls_dir, vm_local_dir=vm_local_tls_dir
    )
    if rows:
        status, code = tls_expiry.worst_result(rows)
        report["checks"].append(
            {
                "name": "tls_expiry",
                "status": status,
                "code": code,
                "certificates": rows,
            }
        )


def run_doctor(
    config: ProductConfig,
    *,
    repo_root: Path = ROOT,
    runner=None,
    deep_verify: bool = False,
    probe_storage: bool = True,
    inventory: bool = True,
    vm_tls_dir: Path | None = None,
    vm_local_tls_dir: Path | None = None,
    uid: int | None = None,
) -> dict:
    """Return sanitized readiness evidence; success does not deploy anything.

    Light mode hashes only manifests and small reranker configuration/code;
    the multi-GB weight files are hashed only when deep_verify is explicit.
    This is a prerequisites check, not an inference or GPU-performance test.
    """
    runner = subprocess_runner if runner is None else runner
    uid = os.geteuid() if uid is None else uid
    report = {
        "schema_version": 1,
        "status": "blocked",
        "source_revision": "unknown",
        "verification": "deep" if deep_verify else "light",
        "session_project": config.session_project,
        "hardware": {
            "cpu_count": os.cpu_count(),
            "ram_bytes": None,
            "gpus": [],
        },
        "checks": [],
    }
    try:
        report["hardware"]["ram_bytes"] = os.sysconf(
            "SC_PHYS_PAGES"
        ) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        pass

    if uid == 0:
        report["checks"].append(
            {
                "name": "operator",
                "status": "blocked",
                "code": "non_root_required",
            }
        )
        return report
    hostname = socket.gethostname()
    report["hardware"]["hostname"] = (
        hostname
        if re.fullmatch(r"[A-Za-z0-9._-]{1,253}", hostname)
        else "unknown"
    )
    report["hardware"]["uid"] = uid
    report["checks"].append({"name": "operator", "status": "ok", "code": "ok"})
    if not _check(
        report,
        "configuration",
        lambda: validate_config(
            config.to_dict(), repo_root=repo_root, uid=uid, inspect_tls=False
        ),
    ):
        return report

    from search.operations.heartbeat.operator import heartbeat_report

    report["heartbeat"] = heartbeat_report(config)
    _tls_checks(report, config, vm_tls_dir, vm_local_tls_dir)
    docker_ok = _runtime_checks(report, config, repo_root, runner)

    _model_checks(report, config, deep_verify)
    _storage_checks(report, config, runner, uid, docker_ok and probe_storage)
    if inventory:
        _persistent_storage(report, config)
    if all(item["status"] in {"ok", "warning"} for item in report["checks"]):
        report["status"] = "ok"
    return report


def _model_checks(report, config, deep_verify):
    if config.model_volume is not None:
        from search.operations import model_volume

        def verify_volume():
            model_volume.admit(config, action="all-pins")
            if deep_verify:
                model_volume.admit(config, action="deep")

        _check(report, "model_volume", verify_volume)
        return
    for name, action in (
        (
            "api_models",
            lambda: _api_models(config.api_model_root, deep_verify),
        ),
        (
            "embedding_model",
            lambda: _embedding_model(config.embedding_model_root, deep_verify),
        ),
        (
            "reranker_model",
            lambda: _reranker_model(config.reranker_model_root, deep_verify),
        ),
    ):
        _check(report, name, action)
