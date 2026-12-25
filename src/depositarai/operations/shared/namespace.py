"""Require directory paths protected from other unprivileged Unix accounts.

Root, the executing account and storage administrators remain trusted. Linux
POSIX permission/ACL-mask and sticky semantics must be enforced by the
filesystem; these checks do not authenticate a daemon or inspect arbitrary ACL
policies.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from depositarai.pinned_directories import PinnedDirectories
from depositarai.private_files import is_private_directory


class NamespaceError(ValueError):
    """A fixed policy diagnostic without paths or private contents."""


def _check_directory(info: os.stat_result):
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid not in {0, os.geteuid()}
        or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)
    ):
        raise NamespaceError("namespace_unsafe")


def check_directory(path: str | Path, *, private: bool = False):
    """Check each directory without following links or changing permissions.

    Policy refusals raise :class:`NamespaceError`; filesystem access failures
    propagate as :class:`OSError` for the caller's domain error handling.
    """
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise NamespaceError("namespace_path_invalid")
    with PinnedDirectories(NamespaceError("namespace_changed")) as folders:
        fd = folders.fds[0]
        info = os.fstat(fd)
        _check_directory(info)
        for name in path.parts[1:]:
            fd, info = folders.open(name, fd)
            _check_directory(info)
            folders.verify()
        if private and not is_private_directory(info):
            raise NamespaceError("namespace_private_directory_unsafe")
