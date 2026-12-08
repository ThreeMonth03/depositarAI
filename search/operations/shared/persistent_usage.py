"""Byte budgets and read-only measurements for operational state."""

from contextlib import contextmanager
import os
import re
import stat
import time


MIB = 1024**2
QUOTA_BYTES = 512 * MIB
SESSION_REDIS_BYTES = 512 * MIB
MODEL_CACHE_BYTES = 64 * 1024 * MIB
CHALLENGE_BYTES = 256 * MIB
CHALLENGE_DATABASE = "anubis.bdb"
_BBOLT_ALLOC_BYTES = 16 * MIB
ENTRY_HISTORY_BYTES = 64 * MIB
ENTRY_STAGING_BYTES = 16 * MIB
MODE_HISTORY_BYTES = 4 * MIB
RECEIPT_BYTES = 16 * MIB
RETIRED_BYTES = 512 * MIB
MODEL_GENERATION = re.compile(r"models-[0-9a-f]{64}")
_MODEL_PARTIAL = re.compile(r"\.models-[0-9a-f]{64}\.partial")


def operation_receipt_entry(name):
    return name.startswith(("op-", "sync-failure-", ".record-"))


def model_generation_entry(name):
    return (
        MODEL_GENERATION.fullmatch(name) is not None
        or _MODEL_PARTIAL.fullmatch(name) is not None
    )


def challenge_next_allocation(used):
    """Estimate the first bbolt growth beyond the current file size."""
    # bbolt 1.5 doubles the mmap from 32 KiB up to the allocation size.
    # Above that size the file grows by the requested pages plus 16 MiB.
    required = used + os.sysconf("SC_PAGE_SIZE")
    if required <= _BBOLT_ALLOC_BYTES:
        return max(32 * 1024, 1 << (required - 1).bit_length())
    return required + _BBOLT_ALLOC_BYTES


def challenge_bytes(path):
    """Measure the file subject to the Anubis file size limit."""
    try:
        with _usage_directory(path) as fd:
            info = os.stat(
                CHALLENGE_DATABASE, dir_fd=fd, follow_symlinks=False
            )
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("persistent_usage_path_unsafe")
            return info.st_size
    except FileNotFoundError:
        return 0


def _entry_bytes(parent, name, *, allocated, deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("persistent_usage_deadline")
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            fd = os.open(
                name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=parent,
            )
            try:
                return directory_bytes(
                    fd, allocated=allocated, deadline=deadline
                )
            finally:
                os.close(fd)
    except FileNotFoundError:
        # Atomic writers may remove or replace a name during doctor.
        return 0
    if stat.S_ISREG(info.st_mode):
        return info.st_blocks * 512 if allocated else info.st_size
    return 0


def directory_bytes(fd, names=None, *, allocated=False, deadline=None):
    """Measure selected entries without following symlinks or reading files."""
    own = 0
    if names is None:
        own = os.fstat(fd).st_blocks * 512 if allocated else 0
        names = os.listdir(fd)
    return own + sum(
        _entry_bytes(fd, name, allocated=allocated, deadline=deadline)
        for name in names
    )


def publication_bytes(fd, *sizes):
    """Allow file block rounding and two metadata blocks per publication."""
    # A network filesystem can report its preferred transfer size here.
    block = min(os.fstatvfs(fd).f_bsize, 64 * 1024)
    return 2 * block + sum((n + block - 1) // block * block for n in sizes)


@contextmanager
def _usage_directory(path):
    if not path.is_absolute() or len(path.parts) < 2 or ".." in path.parts:
        raise ValueError("persistent_usage_path_unsafe")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def path_bytes(path, *, select=None, allocated=False):
    """Measure configured storage, including files left by failed writes."""
    try:
        with _usage_directory(path) as fd:
            names = None if select is None else filter(select, os.listdir(fd))
            return directory_bytes(fd, names, allocated=allocated)
    except FileNotFoundError:
        return 0
