"""Rules for files and folders that only the current user may touch.

The website and the search API ship this module, but not the operator code in
`search/operations/`. Each caller raises its own error.
"""

from __future__ import annotations

import os


def identity(info: os.stat_result) -> tuple[int, ...]:
    """Return what stays the same while nobody changes a file.

    The access time is missing, because reading can update it.
    """
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_mode,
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
