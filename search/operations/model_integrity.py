"""Identify complete model trees by relative names and file contents."""

import hashlib
import json
import os
import select
import signal
import stat
import threading
from contextlib import ExitStack, contextmanager

from scripts import search_model_source as source
from search.operations.config import (
    MODEL_ROLES,
    ModelDigests,
    require_local_storage,
)
from search.operations.shared import private_io
from search.operations.shared.digests import canonical_json_sha256
from search.serialization import canonical_json, strict_json

MANIFEST = "manifest.json"
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
SOURCE_TIMEOUT_SECONDS = 1800
_WORKER_BYTES = 4096
SOURCE_TIMEOUT = "product_model_source_timeout"
VOLUME_INSUFFICIENT_SPACE = "product_model_volume_insufficient_space"
ERROR_CODES = frozenset(
    {
        SOURCE_TIMEOUT,
        VOLUME_INSUFFICIENT_SPACE,
        "product_model_digest_mismatch",
        "product_model_tree_changed",
        "product_model_tree_unreadable",
        "product_model_cache_inventory_mismatch",
        "product_model_volume_metadata_invalid",
        "product_model_volume_helper_failed",
        "product_model_volume_source_invalid",
        "product_model_migration_configs_invalid",
        "product_model_migration_record_invalid",
        "product_model_migration_record_missing",
        "product_model_volume_helper_cleanup_failed",
    }
)


class ModelIntegrityError(ValueError):
    """A model tree failed verification."""

    helper_name: str  # Set on volume helper cleanup failures.


def _close_other_descriptors(keep):
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd > 2 and fd not in keep:
            os.closerange(fd, fd + 1)


def _worker(action, write_fd, keep_fds, error_codes, fallback):
    _close_other_descriptors({write_fd, *keep_fds})
    try:
        result = (None, action())
    except (OSError, ValueError) as error:
        args = error.args
        code = args[0] if len(args) == 1 and type(args[0]) is str else None
        result = (code if code in error_codes else fallback, None)
    finally:
        # Keep the cache lock while source IO is pending. After a completed
        # action, release the worker's reference before replying so a caller
        # receiving a result can retry without waiting for process exit.
        for fd in keep_fds:
            os.close(fd)
    data = canonical_json(result)
    if len(data) <= _WORKER_BYTES:
        os.write(write_fd, data)


def _retire_worker(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    if not os.waitpid(pid, os.WNOHANG)[0]:
        # Hard-mounted NFS can hold a killed task in the kernel. Never join
        # that task on the caller's return path.
        threading.Thread(target=os.waitpid, args=(pid, 0), daemon=True).start()


def _read_worker(read_fd, error_type, fallback, timeout):
    poll = select.poll()
    poll.register(read_fd, select.POLLIN)
    if not poll.poll(max(0, int(timeout * 1000))):
        raise error_type(SOURCE_TIMEOUT)
    data = os.read(read_fd, _WORKER_BYTES)
    if not data:
        raise error_type(fallback)
    code, result = json.loads(data)
    if code is not None:
        raise error_type(code)
    return result


def bounded_model_io(
    action,
    *,
    error_type=ModelIntegrityError,
    error_codes=ERROR_CODES,
    fallback="product_model_tree_unreadable",
    keep_fds=(),
    timeout=None,
):
    """Run blocking source IO without joining a stuck worker on timeout."""
    read_fd, write_fd = os.pipe()
    try:
        pid = os.fork()
        if pid == 0:
            try:
                os.close(read_fd)
                _worker(action, write_fd, keep_fds, error_codes, fallback)
            finally:
                os._exit(0)
        os.close(write_fd)
        write_fd = None
        try:
            timeout = SOURCE_TIMEOUT_SECONDS if timeout is None else timeout
            return _read_worker(read_fd, error_type, fallback, timeout)
        finally:
            _retire_worker(pid)
    finally:
        os.close(read_fd)
        if write_fd is not None:
            os.close(write_fd)


@contextmanager
def open_model_file(root, relative):
    """Read a regular file through its pinned model-root ancestry."""
    parent, name = root.relative_parent(relative)
    named = os.stat(name, dir_fd=parent, follow_symlinks=False)
    source._source_file_policy(named, root.uid, named.st_size)
    fd = os.open(name, source.READ_FLAGS, dir_fd=parent)
    before = source._file_identity(named)
    try:
        if source._file_identity(os.fstat(fd)) != before:
            raise ModelIntegrityError("product_model_tree_changed")
        yield fd, named.st_size
        if (
            source._file_identity(os.fstat(fd)) != before
            or source._file_identity(
                os.stat(name, dir_fd=parent, follow_symlinks=False)
            )
            != before
        ):
            raise ModelIntegrityError("product_model_tree_changed")
    finally:
        os.close(fd)


def file_sha256(fd, size):
    """Hash exactly the recorded bytes from the beginning of a file."""
    digest = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while size:
        block = os.read(fd, min(size, source.CHUNK_BYTES))
        if not block:
            raise ModelIntegrityError("product_model_tree_changed")
        digest.update(block)
        size -= len(block)
    if os.read(fd, 1):
        raise ModelIntegrityError("product_model_tree_changed")
    return digest.hexdigest()


def _cache_file(info, uid):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != uid
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o400
    ):
        raise ModelIntegrityError("product_model_tree_unreadable")


def _cache_directory(info, uid, modes):
    if info.st_uid != uid or stat.S_IMODE(info.st_mode) not in modes:
        raise ModelIntegrityError("product_model_tree_unreadable")


def _directory_entries(
    root, prefix, descriptor, *, cache_modes, deep, sealed_at
):
    for name in os.listdir(descriptor):
        relative = f"{prefix}{name}"
        info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        if (
            sealed_at is not None
            and not stat.S_ISDIR(info.st_mode)
            and info.st_ctime_ns > sealed_at
        ):
            raise ModelIntegrityError("product_model_cache_inventory_mismatch")
        if stat.S_ISDIR(info.st_mode):
            yield relative, None, name, info
        elif deep:
            if cache_modes:
                _cache_file(info, root.uid)
            with open_model_file(root, relative) as (fd, size):
                yield relative, (size, file_sha256(fd, size)), name, info
        else:
            _cache_file(info, root.uid)
            yield relative, info.st_size, name, info


def _verify_inventory(root, directories, files):
    root.verify()
    if any(
        source._file_identity(os.fstat(fd)) != before
        for fd, before in directories
    ) or any(
        source._file_identity(os.stat(name, dir_fd=fd, follow_symlinks=False))
        != before
        for fd, name, before in files
    ):
        raise ModelIntegrityError("product_model_tree_changed")


@contextmanager
def _inventory(root, *, cache_modes=(), deep=True, sealed_at=None, seal=None):
    pending = [("", root.fd)]
    manifest, directories, files = {}, [], []
    while pending:
        prefix, fd = pending.pop()
        info = os.fstat(fd)
        if cache_modes:
            _cache_directory(info, root.uid, cache_modes)
        directories.append((fd, source._file_identity(info)))
        for relative, entry, name, info in _directory_entries(
            root,
            prefix,
            fd,
            cache_modes=cache_modes,
            deep=deep,
            sealed_at=sealed_at,
        ):
            manifest[relative] = entry
            if entry is None:
                child, _ = root.relative_parent(relative + "/_")
                pending.append((relative + "/", child))
            else:
                identity = source._file_identity(info)
                files.append((fd, name, identity))
                if seal is not None:
                    seal[relative] = identity

    def verify():
        _verify_inventory(root, directories, files)

    verify()
    yield manifest, verify
    verify()


@contextmanager
def measured_tree(root):
    """Hash the complete inventory and recheck it after use."""
    with _inventory(root) as (manifest, _):
        yield manifest


def model_manifest(root):
    """Hash all relative names, including empty directories, and bytes."""
    with measured_tree(root) as manifest:
        return manifest


def manifest_digest(manifest):
    return canonical_json_sha256(manifest)


def manifest_digests(manifests):
    return ModelDigests(
        **{role: manifest_digest(manifests[role]) for role in MODEL_ROLES}
    )


def _child_root(root, name):
    fd, _ = root.relative_parent(name + "/_")
    return source._PinnedRoot(
        root.root / name, fd, root.uid, root.records, root.descriptors
    )


def _generation_inventory(
    stack, generation, expected, modes, deep, sealed_at, seal
):
    _cache_directory(os.fstat(generation.fd), generation.uid, modes)
    files = set(os.listdir(generation.fd))
    if files != {MANIFEST, *MODEL_ROLES}:
        raise ModelIntegrityError("product_model_cache_inventory_mismatch")
    manifest = strict_json(
        private_io.read_file(
            generation.fd, MANIFEST, mode=0o400, max_bytes=MAX_MANIFEST_BYTES
        )
    )
    if (
        type(manifest) is not dict
        or set(manifest) != set(MODEL_ROLES)
        or manifest_digests(manifest) != expected
    ):
        raise ModelIntegrityError("product_model_digest_mismatch")
    roots, checks = {}, []
    for role in MODEL_ROLES:
        root = roots[role] = _child_root(generation, role)
        actual, verify = stack.enter_context(
            _inventory(
                root,
                cache_modes=modes,
                deep=deep,
                sealed_at=sealed_at,
                seal=seal[role] if seal is not None else None,
            )
        )
        if actual != _expected_inventory(manifest[role], deep):
            raise ModelIntegrityError(
                "product_model_digest_mismatch"
                if deep
                else "product_model_cache_inventory_mismatch"
            )
        checks.append(verify)
    return manifest, roots, checks


def _expected_inventory(manifest, deep):
    if type(manifest) is not dict:
        raise ModelIntegrityError("product_model_cache_inventory_mismatch")
    return {
        name: _expected_entry(entry, deep) for name, entry in manifest.items()
    }


def _expected_entry(entry, deep):
    if entry is None:
        return None
    if (
        type(entry) is not list
        or len(entry) != 2
        or type(entry[0]) is not int
        or entry[0] < 0
        or type(entry[1]) is not str
    ):
        raise ModelIntegrityError("product_model_cache_inventory_mismatch")
    return tuple(entry) if deep else entry[0]


def generation_identity(fd):
    info = os.fstat(fd)
    return [info.st_dev, info.st_ino]


@contextmanager
def verified_generation(
    path, expected, *, deep=False, staging=False, seal=None
):
    """Pin one generation, authenticating its manifest and actual inventory."""
    require_local_storage(
        path,
        error_code="product_model_cache_storage_not_local",
        single_mount=True,
    )
    with ExitStack() as stack:
        try:
            parent = stack.enter_context(source.open_source_root(path.parent))
            generation = _child_root(parent, path.name)
            modes = {0o500, 0o700} if staging else {0o500}
            before = source._file_identity(os.fstat(generation.fd))
            manifest_info = os.stat(
                MANIFEST, dir_fd=generation.fd, follow_symlinks=False
            )
            manifest_identity = source._file_identity(manifest_info)
            manifest, roots, checks = _generation_inventory(
                stack,
                generation,
                expected,
                modes,
                deep,
                manifest_info.st_ctime_ns if seal is not None else None,
                seal,
            )

        except (OSError, ValueError) as error:
            if isinstance(error, ModelIntegrityError):
                raise
            raise ModelIntegrityError(
                "product_model_tree_unreadable"
            ) from error

        def verify():
            _verify_inventory(
                generation,
                [(generation.fd, before)],
                [(generation.fd, MANIFEST, manifest_identity)],
            )
            for check in checks:
                check()

        verify()
        yield generation, manifest, roots, verify
        verify()


def admitted_cache(config, *, deep=False):
    """Bind the three configured mount paths to one verified generation."""
    generation = config.api_model_root.parent
    if any(
        path != generation / role
        for role, path in config.model_roots().items()
    ):
        raise ModelIntegrityError("product_model_cache_inventory_mismatch")
    return verified_generation(generation, config.model_digests, deep=deep)


def model_digests(config):
    """Read and hash the three configured model roots."""
    result = {}
    try:
        for role, path in config.model_roots().items():
            with source.open_source_root(path) as root:
                result[role] = manifest_digest(model_manifest(root))
    except (OSError, UnicodeError, source.ModelSourceError) as error:
        raise ModelIntegrityError("product_model_tree_unreadable") from error
    return ModelDigests(**result)


def verify_model_digests(config, expected, *, timeout=None):
    """Reject mismatched legacy sources using bounded blocking IO."""

    def verify():
        if model_digests(config) != expected:
            raise ModelIntegrityError("product_model_digest_mismatch")

    bounded_model_io(verify, timeout=timeout)


def source_root_identities(config, *, timeout):
    """Check the legacy bind source ancestry before passing it to Docker."""

    def verify():
        result = {}
        for role, path in config.model_roots().items():
            with source.open_source_root(path) as root:
                result[role] = generation_identity(root.fd)
        return result

    return bounded_model_io(verify, timeout=timeout)
