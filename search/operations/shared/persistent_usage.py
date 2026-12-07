"""Byte budgets and read-only measurements for operational state."""

import os
import stat


MIB = 1024**2
QUOTA_BYTES = 256 * MIB
CHALLENGE_BYTES = 64 * MIB
ENTRY_HISTORY_BYTES = 64 * MIB
ENTRY_STAGING_BYTES = 16 * MIB
MODE_HISTORY_BYTES = 4 * MIB
RECEIPT_BYTES = 16 * MIB
RETIRED_BYTES = 512 * MIB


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
        # Atomic writers may remove or replace a name during doctor.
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


def publication_bytes(fd, *sizes):
    """Allow file block rounding and two metadata blocks per publication."""
    # A network filesystem can report its preferred transfer size here.
    block = min(os.fstatvfs(fd).f_bsize, 64 * 1024)
    return 2 * block + sum((n + block - 1) // block * block for n in sizes)


def path_bytes(path, *, prefix=None, allocated=False):
    """Measure configured storage, including files left by failed writes."""
    if not path.is_absolute() or len(path.parts) < 2 or ".." in path.parts:
        raise ValueError("persistent_usage_path_unsafe")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        names = None
        if prefix is not None:
            names = [
                name for name in os.listdir(fd) if name.startswith(prefix)
            ]
        return directory_bytes(fd, names, allocated=allocated)
    except FileNotFoundError:
        return 0
    finally:
        os.close(fd)
