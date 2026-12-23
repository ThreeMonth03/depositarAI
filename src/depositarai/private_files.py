"""Rules for files and folders that only the current user may touch.

The website and the search API ship this module, but not the operator code in
`src/depositarai/operations/`. Each caller raises its own error.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Collection
from pathlib import Path

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def is_private_file(
    info: os.stat_result, modes: Collection[int] = (0o600,), links: int = 1
) -> bool:
    """Tell whether only the current user can use a regular file."""
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and info.st_nlink == links
        and stat.S_IMODE(info.st_mode) in modes
    )


def is_private_directory(info: os.stat_result, mode: int = 0o700) -> bool:
    """Tell whether only the current user can use a directory."""
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == mode
    )


def directory_identity(info: os.stat_result) -> tuple[int, ...]:
    """Return what stays the same in a folder while its entries change."""
    return info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode


def identity(info: os.stat_result) -> tuple[int, ...]:
    """Return what stays the same while nobody changes a file.

    The access time is missing, because reading can update it.
    """
    return (
        *directory_identity(info),
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def unchanged(
    before: os.stat_result,
    fd: int,
    path: str | os.PathLike[str],
    *,
    dir_fd: int | None = None,
) -> bool:
    """Tell whether an open file and its name still match an earlier state.

    A deleted file counts as changed.
    """
    # The name comes last, so that a swap during this check is noticed too.
    if identity(before) != identity(os.fstat(fd)):
        return False
    named = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    return identity(before) == identity(named)


def open_directory_path(path: str | os.PathLike[str]) -> int:
    """Open a folder without following a link in any part of its path."""
    path = Path(path)
    if path.anchor != "/" or ".." in path.parts:
        raise ValueError("private_io_directory_path_unsafe")
    fd = os.open("/", DIRECTORY)
    for name in path.parts[1:]:
        parent = fd
        try:
            fd = os.open(name, DIRECTORY, dir_fd=parent)
        finally:
            os.close(parent)
    return fd
