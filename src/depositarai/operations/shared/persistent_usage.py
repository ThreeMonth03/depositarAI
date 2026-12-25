"""Byte budgets and read-only measurements for operational state."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path

from depositarai.private_files import DIRECTORY, open_directory_path

MIB = 1024**2
QUOTA_BYTES = 512 * MIB
MODEL_CACHE_BYTES = 64 * 1024 * MIB
MODEL_SPACE_RESERVE_BYTES = 1024 * MIB
RECEIPT_BYTES = 16 * MIB


def operation_receipt_entry(name: str):
    return name.startswith(("op-", "sync-failure-", ".record-"))


def _entry_bytes(parent: int, name: str, *, allocated: bool):
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            fd = os.open(name, DIRECTORY, dir_fd=parent)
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


def directory_bytes(
    fd: int, names: Iterable[str] | None = None, *, allocated: bool = False
):
    """Measure selected entries without following symlinks or reading files."""
    own = 0
    if names is None:
        own = os.fstat(fd).st_blocks * 512 if allocated else 0
        names = os.listdir(fd)
    return own + sum(
        _entry_bytes(fd, name, allocated=allocated) for name in names
    )


@contextmanager
def _usage_directory(path: Path):
    if path.anchor != "/" or len(path.parts) < 2 or ".." in path.parts:
        raise ValueError("persistent_usage_path_unsafe")
    fd = open_directory_path(path)
    try:
        yield fd
    finally:
        os.close(fd)
