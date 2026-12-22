"""Byte budgets and read-only measurements for operational state."""

import os
import stat
from contextlib import contextmanager

MIB = 1024**2
QUOTA_BYTES = 512 * MIB
MODEL_CACHE_BYTES = 64 * 1024 * MIB
MODEL_SPACE_RESERVE_BYTES = 1024 * MIB
RECEIPT_BYTES = 16 * MIB


def operation_receipt_entry(name):
    return name.startswith(("op-", "sync-failure-", ".record-"))


def _entry_bytes(parent, name, *, allocated):
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            fd = os.open(
                name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=parent,
            )
            try:
                return directory_bytes(fd, allocated=allocated)
            finally:
                os.close(fd)
    except FileNotFoundError:
        # Atomic writers may remove or replace a name during the scan.
        return 0
    if stat.S_ISREG(info.st_mode):
        return info.st_blocks * 512 if allocated else info.st_size
    return 0


def directory_bytes(fd, names=None, *, allocated=False):
    """Measure selected entries without following symlinks or reading files."""
    own = 0
    if names is None:
        own = os.fstat(fd).st_blocks * 512 if allocated else 0
        names = os.listdir(fd)
    return own + sum(
        _entry_bytes(fd, name, allocated=allocated) for name in names
    )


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
