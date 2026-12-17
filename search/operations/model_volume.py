"""Publish and admit local, content-addressed Docker model volumes."""

import errno
import fcntl
import hashlib
import os
import re
import socket
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from http.client import HTTPException, HTTPResponse
from pathlib import Path
from types import SimpleNamespace

from search.operations import model_cache
from search.operations import model_integrity as integrity
from search.operations.config import (
    MODEL_ROLES,
    MODEL_VOLUME_NAME,
    ROOT,
    ModelDigests,
    model_volume_name,
    require_local_storage,
)
from search.operations.shared import persistent_usage, private_io
from search.operations.shared.digests import canonical_json_sha256
from search.serialization import strict_json

PUBLISHED = Path("/tmp/cache/models")
STAGING = Path("/staging/cache")
SOURCES = Path("/sources")
SEAL = "seal.json"
LABEL = "org.depositar.models.digest"
STAGE_LABEL = "org.depositar.models.staging"
STAGE_NAME = re.compile(r"depositar-model-stage-[0-9a-f]{64}")
DOCKER_SOCKET = "/var/run/docker.sock"
DOCKER = ("docker", "--host", "unix://" + DOCKER_SOCKET)
COMMAND_FAILED = "product_model_volume_helper_failed"
CLEANUP_FAILED = "product_model_volume_helper_cleanup_failed"
CLEANUP_STEPS = (
    "identify_the_leftover_model_helper_for_this_attempt",
    "remove_only_that_helper_and_verify_it_is_absent",
    "rerun_preflight_before_stopping_services",
)
METADATA_INVALID = "product_model_volume_metadata_invalid"
SYNC_LOCK_ROOT = Path("/tmp")
WORKER_ERROR_CODES = integrity.ERROR_CODES | model_cache.ERROR_CODES
_PROBE_DEADLINE = ContextVar("model_volume_probe_deadline", default=None)


@contextmanager
def probe_deadline(deadline):
    """Bound nested volume probes during preparation."""
    token = _PROBE_DEADLINE.set(deadline)
    try:
        yield
    finally:
        _PROBE_DEADLINE.reset(token)


def _call(args, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise integrity.ModelIntegrityError(integrity.SOURCE_TIMEOUT)
    try:
        return subprocess.run(
            [*DOCKER, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=remaining,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise integrity.ModelIntegrityError(integrity.SOURCE_TIMEOUT) from None
    except OSError:
        raise integrity.ModelIntegrityError(COMMAND_FAILED) from None


def _result(response, error=COMMAND_FAILED):
    if response.returncode == 0 and len(response.stdout) <= 65536:
        try:
            return strict_json(response.stdout)
        except ValueError:
            pass
    raise integrity.ModelIntegrityError(error)


def _labels(name, *, staging=False):
    if staging:
        return {STAGE_LABEL: name}
    return {LABEL: name.removeprefix("depositar-models-")}


def _check_metadata(rows, name, labels):
    if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict:
        raise integrity.ModelIntegrityError(METADATA_INVALID)
    info = rows[0]
    if (
        info.get("Name") != name
        or info.get("Driver") != "local"
        or info.get("Scope") != "local"
        or info.get("Options") not in (None, {})
        or info.get("Labels") != labels
        or not info.get("CreatedAt")
    ):
        raise integrity.ModelIntegrityError(METADATA_INVALID)
    return info


def _inspect(name, deadline, *, staging=False):
    return _check_metadata(
        _result(
            _call(["volume", "inspect", name], deadline), METADATA_INVALID
        ),
        name,
        _labels(name, staging=staging),
    )


def _volume_usage_rows():
    # The daemon can measure local volumes without mounting them or starting
    # a helper. Restrict the request to volume statistics.
    budget = 1024**2
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(DOCKER_SOCKET)
        connection.sendall(
            b"GET /system/df?type=volume HTTP/1.1\r\n"
            b"Host: localhost\r\nConnection: close\r\n\r\n"
        )
        with HTTPResponse(connection) as response:
            response.begin()
            if response.status != 200:
                raise ValueError(COMMAND_FAILED)
            raw = response.read(budget + 1)
    if len(raw) > budget:
        raise ValueError(COMMAND_FAILED)
    rows = strict_json(raw)["Volumes"]
    if not isinstance(rows, list):
        raise ValueError(COMMAND_FAILED)
    return rows


def disk_usage(configured):
    """Sum sealed generations and staging volumes inside a bounded worker."""
    try:
        sizes = {}
        for row in _volume_usage_rows():
            name = row["Name"]
            staging = STAGE_NAME.fullmatch(name) is not None
            if not staging and not MODEL_VOLUME_NAME.fullmatch(name):
                continue
            _check_metadata([row], name, _labels(name, staging=staging))
            size = row["UsageData"]["Size"]
            if type(size) is not int or size < 0 or name in sizes:
                raise ValueError(METADATA_INVALID)
            sizes[name] = size
        if configured not in sizes:
            raise ValueError(METADATA_INVALID)
        return sum(sizes.values())
    except (HTTPException, KeyError, TypeError) as error:
        raise ValueError(COMMAND_FAILED) from error


def _create_volume(name, deadline, *, staging=False):
    arguments = ["volume", "create", "--driver", "local"]
    for key, value in _labels(name, staging=staging).items():
        arguments.extend(("--label", f"{key}={value}"))
    if _call([*arguments, name], deadline).returncode:
        raise integrity.ModelIntegrityError(METADATA_INVALID)
    return _inspect(name, deadline, staging=staging)


def _bind(path, target, *, readonly=True):
    spec = f"type=bind,src={path},dst={target}"
    if readonly:
        spec += ",ro,bind-propagation=rprivate,bind-recursive=readonly"
    return spec


def _volume(name, target, *, readonly):
    spec = f"type=volume,src={name},dst={target}"
    return spec + ",ro,volume-nocopy" if readonly else spec


def _helper_arguments(name, mounts, args):
    from search.operations.doctor import PROBE_IMAGE

    argv = [
        "create",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--env",
        "NVIDIA_VISIBLE_DEVICES=void",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--user",
        f"{os.geteuid()}:{os.getegid()}",
        "--workdir",
        "/tooling",
        "--mount",
        _bind(ROOT, "/tooling"),
    ]
    for mount in mounts:
        argv.extend(("--mount", mount))
    return [
        *argv,
        PROBE_IMAGE,
        "python",
        "-S",
        "-B",
        "-m",
        "search.operations.model_volume",
        *args,
    ]


def _helper_result(response):
    status = _result(response)
    if type(status) is not dict or not {"status"} <= status.keys():
        raise integrity.ModelIntegrityError(COMMAND_FAILED)
    if status["status"] == "error":
        code = status.get("code")
        raise integrity.ModelIntegrityError(
            code
            if type(code) is str and code in WORKER_ERROR_CODES
            else COMMAND_FAILED
        )
    return status


def _helper(mounts, args, deadline):
    name = "depositar-model-helper-" + uuid.uuid4().hex
    argv = _helper_arguments(name, mounts, args)
    timed_out = False
    created = False
    try:
        if _call(argv, deadline).returncode:
            raise integrity.ModelIntegrityError(COMMAND_FAILED)
        created = True
        return _helper_result(_call(["start", "--attach", name], deadline))
    except integrity.ModelIntegrityError as error:
        timed_out = error.args == (integrity.SOURCE_TIMEOUT,)
        raise
    finally:
        # Killing the attached CLI does not stop the daemon's process.
        # The random name belongs only to this invocation, including a
        # timed-out create. Forced removal sends SIGKILL before removing it.
        if created or timed_out:
            _remove_helper(name)


def _remove_helper(name):
    deadline = time.monotonic() + 10
    try:
        result = _call(["container", "rm", "--force", name], deadline)
        if not result.returncode:
            return
        # A timed-out create may never have reached the daemon. Distinguish
        # proven absence from an unavailable daemon or failed removal.
        listing = _call(
            ["container", "ls", "-aq", "--filter", f"name=^/{name}$"],
            deadline,
        )
        if listing.returncode == 0 and not listing.stdout.strip():
            return
    except integrity.ModelIntegrityError:
        pass
    error = integrity.ModelIntegrityError(CLEANUP_FAILED)
    error.helper_name = name
    raise error from None


def _deadline():
    return time.monotonic() + integrity.SOURCE_TIMEOUT_SECONDS


@contextmanager
def _sync_lock():
    # The daemon and staging names are shared across checkouts and state roots.
    # Keep the lock inode in place so every invocation locks the same object.
    path = SYNC_LOCK_ROOT / f"depositar-model-volume-sync-{os.geteuid()}"
    fd = private_io.open_directory(path, create=True)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise model_cache.ModelCacheError(
                "product_model_cache_busy"
            ) from None
        yield
    finally:
        os.close(fd)


def sync(config):
    """Stage and verify source content before allocating a published name."""
    if config.model_volume is not None:
        raise integrity.ModelIntegrityError(
            "product_model_volume_source_invalid"
        )
    paths = config.model_roots()
    key = private_io.canonical(
        [os.geteuid(), {role: str(path) for role, path in paths.items()}]
    )
    staging = "depositar-model-stage-" + hashlib.sha256(key).hexdigest()
    deadline = _deadline()
    roots = integrity.source_root_identities(
        config, timeout=deadline - time.monotonic()
    )
    with _sync_lock():
        return _sync(config, paths, staging, roots, deadline)


def _sync(config, paths, staging, roots, deadline):
    _create_volume(staging, deadline, staging=True)
    measured = _helper(
        [
            _volume(staging, "/tmp", readonly=False),
            *(_bind(path, f"/sources/{role}") for role, path in paths.items()),
        ],
        ["stage", private_io.canonical(roots).decode()],
        deadline,
    )
    digests = ModelDigests(**measured["model_digests"])
    if config.model_digests not in (None, digests):
        raise integrity.ModelIntegrityError("product_model_digest_mismatch")
    name = model_volume_name(digests)
    metadata = _create_volume(name, deadline)
    result = _helper(
        [
            _volume(staging, "/staging", readonly=True),
            _volume(name, "/tmp", readonly=False),
        ],
        ["publish", private_io.canonical(digests.to_dict()).decode()],
        deadline,
    )
    if _inspect(name, deadline) != metadata:
        raise integrity.ModelIntegrityError(METADATA_INVALID)
    _call(["volume", "rm", staging], deadline)
    return {
        "status": result["status"],
        "model_volume": name,
        "model_digests": digests.to_dict(),
    }


def probe(
    name, digests, *, action="inventory", deadline=None, destination=None
):
    """Check the registered volume and its exact sealed on-disk generation."""
    if name != model_volume_name(digests):
        raise integrity.ModelIntegrityError(METADATA_INVALID)
    deadline = _deadline() if deadline is None else deadline
    cap = _PROBE_DEADLINE.get()
    if cap is not None:
        deadline = min(deadline, cap)
    before = _inspect(name, deadline)
    mounts = [_volume(name, "/tmp", readonly=True)]
    if destination is not None:
        mounts.append(_bind(destination, "/export", readonly=False))
    outcome = _helper(
        mounts,
        [action, private_io.canonical(digests.to_dict()).decode()],
        deadline,
    )
    if _inspect(name, deadline) != before:
        raise integrity.ModelIntegrityError(METADATA_INVALID)
    return {**outcome, "volume_created_at": before["CreatedAt"]}


def admit(config, **options):
    return probe(config.model_volume, config.model_digests, **options)


@contextmanager
def verified_models(config, *, include_embedding, deadline, expected):
    action = "all-pins" if include_embedding else "inference-pins"
    before = admit(config, action=action, deadline=deadline)

    def verify():
        if admit(config, action=action, deadline=deadline) != before:
            raise integrity.ModelIntegrityError(
                "product_model_cache_inventory_mismatch"
            )

    verify.file_identity_sha256 = hashlib.sha256(
        private_io.canonical(before)
    ).hexdigest()
    if expected not in (None, verify.file_identity_sha256):
        raise integrity.ModelIntegrityError("product_model_digest_mismatch")
    yield before["plans"], verify
    verify()


@contextmanager
def _writable_cache():
    require_local_storage(Path("/tmp"), error_code=METADATA_INVALID)
    path = PUBLISHED.parent
    path.mkdir(mode=0o700, exist_ok=True)
    with model_cache._cache_directory(path) as cache:
        yield cache


def _remaining_bytes(stage, relative, size):
    try:
        parent, name = stage.relative_parent(relative, private=True)
        prior = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return size
    model_cache._stage_info(prior, stage.uid)
    if stat.S_IMODE(prior.st_mode) == 0o400:
        return 0
    return size - prior.st_size if prior.st_size <= size else size


def _check_space(stage, manifests):
    remaining = sum(
        _remaining_bytes(stage, f"{role}/{relative}", entry[0])
        for role, manifest in manifests.items()
        for relative, entry in manifest.items()
        if entry is not None
    )
    space = os.fstatvfs(stage.fd)
    if (
        space.f_bavail * space.f_frsize
        < remaining + persistent_usage.MODEL_SPACE_RESERVE_BYTES
    ):
        raise integrity.ModelIntegrityError(
            integrity.VOLUME_INSUFFICIENT_SPACE
        )


def _stage(expected_roots):
    paths = {role: SOURCES / role for role in MODEL_ROLES}
    actual = {}
    for role, path in paths.items():
        info = path.stat(follow_symlinks=False)
        actual[role] = [info.st_dev, info.st_ino]
    if actual != expected_roots:
        raise integrity.ModelIntegrityError("product_model_tree_changed")
    source = SimpleNamespace(model_roots=lambda: paths, model_digests=None)
    with _writable_cache() as cache:
        generation, pending, value, identity = model_cache._stage(
            cache, source, check_space=_check_space
        )
        model_cache._publish(
            cache, generation, pending, ModelDigests(**value), identity
        )
    return {"status": "staged", "model_digests": value}


def _publish(digests):
    generation = "models-" + model_volume_name(digests).rsplit("-", 1)[1]
    with (
        integrity.verified_generation(STAGING / generation, digests) as (
            _,
            manifests,
            roots,
            _,
        ),
        _writable_cache() as cache,
    ):
        pending, identity = model_cache._stage_generation(
            cache,
            PUBLISHED.name,
            roots,
            manifests,
            digests,
            check_space=_check_space,
        )
        if pending is not None:
            _record_seal(cache.fd, cache.root / pending, digests)
        status = model_cache._publish(
            cache, PUBLISHED.name, pending, digests, identity
        )
    _admit("inventory", digests)
    return {"status": status}


def _record_seal(cache_fd, path, digests):
    seal = {role: {} for role in MODEL_ROLES}
    with integrity.verified_generation(path, digests, seal=seal):
        digest = canonical_json_sha256(seal)
        try:
            prior = os.stat(SEAL, dir_fd=cache_fd, follow_symlinks=False)
        except FileNotFoundError:
            prior = None
        if prior is not None:
            model_cache._stage_info(prior, os.geteuid())
            if stat.S_IMODE(prior.st_mode) == 0o400:
                if _read_seal(cache_fd) != digest:
                    raise integrity.ModelIntegrityError(
                        "product_model_cache_inventory_mismatch"
                    )
                return
        model_cache._write_manifest(cache_fd, SEAL, prior, digest)


def _read_seal(cache_fd):
    return strict_json(
        private_io.read_file(cache_fd, SEAL, mode=0o400, max_bytes=128)
    )


def _expected_seal():
    cache_fd = private_io.open_directory(PUBLISHED.parent)
    try:
        if set(os.listdir(cache_fd)) != {PUBLISHED.name, SEAL}:
            raise integrity.ModelIntegrityError(
                "product_model_cache_inventory_mismatch"
            )
        return _read_seal(cache_fd)
    finally:
        os.close(cache_fd)


def _verify_pins(roots, manifests, action, digests):
    from search.catalog import embedding
    from search.operations import doctor
    from search.operations.deployment import inference

    plans = {}
    if action != "embedding-pins":
        plans = inference._model_plans(
            {role: root.root for role, root in roots.items()}
        )
    if action != "inference-pins":
        plans["embedding"] = doctor._ollama_files(
            roots["embedding"].root,
            {embedding.MODEL: embedding.manifest_digest(digests.embedding)},
        )
    for role, files in plans.items():
        for file, info in files.items():
            if manifests[role].get(file) != [info["bytes"], info["sha256"]]:
                raise integrity.ModelIntegrityError(
                    "product_model_digest_mismatch"
                )
    return plans


def _admit(action, digests):
    expected = _expected_seal()
    seal = {role: {} for role in MODEL_ROLES}
    with integrity.verified_generation(
        PUBLISHED, digests, deep=action == "deep", seal=seal
    ) as (generation, manifests, roots, _):
        if canonical_json_sha256(seal) != expected:
            raise integrity.ModelIntegrityError(
                "product_model_cache_inventory_mismatch"
            )
        outcome = {
            "status": "verified",
            "generation": integrity.generation_identity(generation.fd),
            "inventory_sha256": expected,
        }
        if action in {
            "embedding-pins",
            "inference-pins",
            "all-pins",
            "export",
        }:
            outcome["plans"] = _verify_pins(roots, manifests, action, digests)
        if action == "export":
            _export(roots, manifests, outcome["plans"])
        return outcome


def _export(roots, manifests, plans):
    from scripts import search_model_source

    for role, files in plans.items():
        target = Path("/export") / role
        target.mkdir(mode=0o700)
        with search_model_source.open_private_root(target) as pinned:
            model_cache._copy_tree(
                roots[role],
                pinned,
                {file: manifests[role][file] for file in files},
            )


def _worker(args):
    action, value = args
    parsed = strict_json(value.encode())
    if action == "stage":
        return _stage(parsed)
    digests = ModelDigests(**parsed)
    if action == "publish":
        return _publish(digests)
    return _admit(action, digests)


def main(args):
    try:
        result = _worker(args)
    except (OSError, ValueError) as error:
        code = error.args[0] if len(error.args) == 1 else None
        if isinstance(error, OSError) and error.errno == errno.ENOSPC:
            code = integrity.VOLUME_INSUFFICIENT_SPACE
        result = {
            "status": "error",
            "code": code
            if type(code) is str and code in WORKER_ERROR_CODES
            else COMMAND_FAILED,
        }
    print(private_io.canonical(result).decode())


if __name__ == "__main__":
    main(sys.argv[1:])
