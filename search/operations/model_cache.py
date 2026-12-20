"""Stage a verified model-cache generation without locking product state."""

import fcntl
import hashlib
import os
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from scripts import search_model_source as source
from search.operations import model_integrity as integrity
from search.operations.config import (
    ROOT,
    ModelDigests,
    _root_path,
    require_local_storage,
)
from search.operations.shared import private_io
from search.operations.shared.paths import paths_overlap

ERROR_CODES = frozenset(
    {
        "product_model_cache_busy",
        "product_model_cache_file_changed",
        "product_model_cache_file_digest_mismatch",
        "product_model_cache_file_unsafe",
        "product_model_cache_inventory_mismatch",
        "product_model_cache_io_failed",
        "product_model_cache_overlap",
        "product_model_cache_short_write",
        "product_model_cache_source_changed",
        "product_model_digest_mismatch",
        "product_model_tree_changed",
        "product_model_tree_unreadable",
        integrity.SOURCE_TIMEOUT,
    }
)


class ModelCacheError(ValueError):
    """A fixed diagnostic for an unsuccessful cache sync."""


def _cache_path(config, path):
    path = _root_path(
        str(path), repo_root=ROOT, home=Path.home(), inspect=False
    )
    protected = (config.state_root, *config.model_roots().values())
    if any(paths_overlap(path, root) for root in protected):
        raise ModelCacheError("product_model_cache_overlap")
    return path


@contextmanager
def _cache_directory(path):
    require_local_storage(
        path,
        error_code="product_model_cache_storage_not_local",
        single_mount=True,
    )
    with source.open_private_root(path) as cache:
        try:
            fcntl.flock(cache.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ModelCacheError("product_model_cache_busy") from None
        yield cache


def _ensure_directory(parent, name):
    if name not in os.listdir(parent.fd):
        fd = private_io.open_child_directory(parent.fd, name, create=True)
        os.close(fd)
    return integrity._child_root(parent, name)


def _stage_info(info, uid):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != uid
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) not in {0o400, 0o600}
    ):
        raise ModelCacheError("product_model_cache_file_unsafe")


def _write_remaining(source_fd, target_fd, *, start, size):
    os.lseek(source_fd, start, os.SEEK_SET)
    os.lseek(target_fd, start, os.SEEK_SET)
    while start < size:
        block = os.read(source_fd, min(size - start, source.CHUNK_BYTES))
        if not block:
            raise ModelCacheError("product_model_cache_source_changed")
        start += len(block)
        view = memoryview(block)
        while view:
            written = os.write(target_fd, view)
            if written <= 0:
                raise ModelCacheError("product_model_cache_short_write")
            view = view[written:]


def _copy_remaining(src, relative, fd, size, sha256):
    start = os.fstat(fd).st_size
    if start > size:
        os.ftruncate(fd, 0)
        start = 0
    with integrity.open_model_file(src, relative) as (source_fd, actual_size):
        if actual_size != size:
            raise ModelCacheError("product_model_cache_source_changed")
        _write_remaining(source_fd, fd, start=start, size=size)
    if integrity.file_sha256(fd, size) != sha256:
        # A damaged saved prefix must never become a verified file. Clear
        # the unverified bytes so a retry can fetch the file from the start.
        os.ftruncate(fd, 0)
        os.fsync(fd)
        raise ModelCacheError("product_model_cache_file_digest_mismatch")
    os.fsync(fd)
    os.fchmod(fd, 0o400)
    os.fsync(fd)


def _open_partial(parent, name, prior):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    if prior is None:
        return os.open(
            name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent
        )
    fd = os.open(name, flags, dir_fd=parent)
    if source._file_identity(os.fstat(fd)) != source._file_identity(prior):
        os.close(fd)
        raise ModelCacheError("product_model_cache_file_changed")
    return fd


def _copy_file(src, target, relative, expected):
    size, sha256 = expected
    parent, name = target.relative_parent(relative, private=True, create=True)
    try:
        prior = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        prior = None
    if prior is not None:
        _stage_info(prior, target.uid)
        if stat.S_IMODE(prior.st_mode) == 0o400:
            # The complete tree is hashed again before publication.
            return
    fd = _open_partial(parent, name, prior)
    try:
        _copy_remaining(src, relative, fd, size, sha256)
        if source._file_identity(os.fstat(fd)) != source._file_identity(
            os.stat(name, dir_fd=parent, follow_symlinks=False)
        ):
            raise ModelCacheError("product_model_cache_file_changed")
        os.fsync(parent)
    finally:
        os.close(fd)


def _copy_tree(src, target, manifest):
    for relative, entry in sorted(manifest.items()):
        if entry is None:
            target.relative_parent(relative + "/_", private=True, create=True)
        else:
            _copy_file(src, target, relative, entry)


def _stage_manifest(stage, roots, manifests, *, check_space):
    name = integrity.MANIFEST
    try:
        prior = os.stat(name, dir_fd=stage.fd, follow_symlinks=False)
    except FileNotFoundError:
        prior = None
    if prior is not None:
        _stage_info(prior, stage.uid)
        if stat.S_IMODE(prior.st_mode) == 0o400:
            # A retry may find a verified manifest and partly sealed dirs.
            if check_space is not None:
                check_space(stage, {})
            return
    if check_space is not None:
        check_space(stage, manifests)
    for role, src in roots.items():
        _copy_tree(src, _ensure_directory(stage, role), manifests[role])
    _write_manifest(stage.fd, name, prior, manifests)


def _write_manifest(parent_fd, name, prior, manifests):
    data = private_io.canonical(manifests)
    if len(data) > integrity.MAX_MANIFEST_BYTES:
        raise ModelCacheError("product_model_cache_inventory_mismatch")
    fd = _open_partial(parent_fd, name, prior)
    with os.fdopen(fd, "wb") as stream:
        os.ftruncate(fd, 0)
        stream.write(data)
        stream.flush()
        os.fsync(fd)
        os.fchmod(fd, 0o400)
        os.fsync(fd)
    os.fsync(parent_fd)


def _seal_generation(path, digests):
    with ExitStack() as held:
        with integrity.verified_generation(
            path, digests, deep=True, staging=True
        ) as (stage, _, roots, _):
            directories = [stage.fd]
            for root in roots.values():
                directories.extend(root.directory_fds.values())
            pinned = []
            for fd in directories:
                duplicate = os.dup(fd)
                held.callback(os.close, duplicate)
                pinned.append(duplicate)
            identity = integrity.generation_identity(stage.fd)
        for fd in reversed(pinned):
            if stat.S_IMODE(os.fstat(fd).st_mode) != 0o500:
                os.fchmod(fd, 0o500)
            os.fsync(fd)
    return identity


def _stage_generation(
    cache, generation, roots, manifests, digests, *, check_space=None
):
    if generation in os.listdir(cache.fd):
        with integrity.verified_generation(
            cache.root / generation, digests, deep=True
        ) as (opened, _, _, _):
            return None, integrity.generation_identity(opened.fd)
    pending = "." + generation + ".partial"
    # Copy descriptors retain their original modes until they are closed.
    # Keep the writer's lock and ancestry proof separate from those FDs.
    with source.open_private_root(cache.root) as staging:
        if integrity.generation_identity(staging.fd) != (
            integrity.generation_identity(cache.fd)
        ):
            raise ModelCacheError("product_model_cache_inventory_mismatch")
        stage = _ensure_directory(staging, pending)
        integrity._cache_directory(
            os.fstat(stage.fd), stage.uid, {0o500, 0o700}
        )
        _stage_manifest(stage, roots, manifests, check_space=check_space)
    return pending, _seal_generation(cache.root / pending, digests)


def _verify_publication(path, digests, identity):
    with integrity.verified_generation(path, digests) as (opened, _, _, _):
        if integrity.generation_identity(opened.fd) != identity:
            raise ModelCacheError("product_model_cache_inventory_mismatch")


def _publish(cache, generation, pending, digests, identity):
    cache.verify()
    if pending is None:
        _verify_publication(cache.root / generation, digests, identity)
        return "reused"
    if generation in os.listdir(cache.fd):
        raise ModelCacheError("product_model_cache_inventory_mismatch")
    _verify_publication(cache.root / pending, digests, identity)
    os.rename(pending, generation, src_dir_fd=cache.fd, dst_dir_fd=cache.fd)
    _verify_publication(cache.root / generation, digests, identity)
    os.fsync(cache.fd)
    return "published"


def _stage(cache, config, *, check_space=None):
    with ExitStack() as stack:
        roots = {
            role: stack.enter_context(source.open_source_root(path))
            for role, path in config.model_roots().items()
        }
        manifests = {
            role: stack.enter_context(integrity.measured_tree(root))
            for role, root in roots.items()
        }
        digests = integrity.manifest_digests(manifests)
        if (
            config.model_digests is not None
            and config.model_digests != digests
        ):
            raise ModelCacheError("product_model_digest_mismatch")
        value = digests.to_dict()
        digest = hashlib.sha256(private_io.canonical(value)).hexdigest()
        generation = "models-" + digest
        pending, identity = _stage_generation(
            cache,
            generation,
            roots,
            manifests,
            digests,
            check_space=check_space,
        )
    return generation, pending, value, identity


def sync_model_cache(config, destination):
    """Resume partial files and publish a complete versioned generation."""
    try:
        path = _cache_path(config, destination)
        with _cache_directory(path) as cache:
            try:
                generation, pending, value, identity = (
                    integrity.bounded_model_io(
                        lambda: _stage(cache, config),
                        error_codes=ERROR_CODES,
                        fallback="product_model_cache_io_failed",
                        keep_fds=cache.descriptors,
                    )
                )
            except integrity.ModelIntegrityError as error:
                raise ModelCacheError(*error.args) from None
            status = _publish(
                cache, generation, pending, ModelDigests(**value), identity
            )
    except (OSError, UnicodeError, source.ModelSourceError) as error:
        raise ModelCacheError("product_model_cache_io_failed") from error
    return {
        "status": status,
        "generation": generation,
        "model_digests": value,
    }
