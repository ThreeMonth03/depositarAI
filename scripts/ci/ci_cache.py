"""Lock and retain the local CI environments."""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

ENVIRONMENT_KEY = re.compile(r"[0-9a-f]{64}(?:-[0-9a-f]{64}){2}")


class LockBusyError(Exception):
    """A non-blocking flock found another holder."""


@contextmanager
def file_lock(path: Path, mode: int) -> Iterator[None]:
    """Hold a lock on the inode currently named by path."""
    while True:
        fd = os.open(
            path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
        )
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError("cache lock must be a regular file")
            try:
                fcntl.flock(fd, mode)
            except BlockingIOError as error:
                raise LockBusyError from error
            # A waiter can acquire an unlinked lock after an eviction.
            try:
                named = path.lstat()
            except FileNotFoundError:
                continue
            if os.path.samestat(opened, named):
                yield
                return
        finally:
            os.close(fd)


def warn(error: OSError | ValueError, key: str = "cache") -> None:
    print(f"ci-cache: warning: {key[:12]}: {error}", file=sys.stderr)


def mark_used(environment: Path) -> None:
    # Frozen directories do not change mtime naturally on cache hits.
    try:
        os.utime(environment, follow_symlinks=False)
    except OSError as error:
        warn(error, environment.name)


def candidates(cache: Path) -> list[tuple[int, Path]]:
    entries = []
    for path in cache.iterdir():
        if ENVIRONMENT_KEY.fullmatch(path.name):
            metadata = path.lstat()
            if stat.S_ISDIR(metadata.st_mode):
                entries.append((metadata.st_mtime_ns, path))
    return sorted(entries)


def remove_tree(path: Path) -> int:
    size = 0
    for _, _, files, fd in os.fwalk(path, follow_symlinks=False):
        metadata = os.fstat(fd)
        size += metadata.st_blocks * 512
        # Unlinking only requires write access to the containing directory.
        os.fchmod(fd, stat.S_IMODE(metadata.st_mode) | stat.S_IWUSR)
        size += 512 * sum(
            os.stat(name, dir_fd=fd, follow_symlinks=False).st_blocks
            for name in files
        )
    shutil.rmtree(path)
    return size


def evict_one(environment: Path, last_used: int) -> bool:
    lock = environment.with_suffix(".lock")
    with file_lock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB):
        metadata = environment.lstat()
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_mtime_ns != last_used
        ):
            return False
        # A failed deletion must not leave a partially removed cache hit.
        retired = environment.with_name(f".evict-{uuid4().hex}")
        environment.rename(retired)
        try:
            size = remove_tree(retired)
        except OSError as error:
            warn(error, environment.name)
        else:
            print(
                f"ci-cache: evicted {environment.name[:12]} ({size} bytes)",
                file=sys.stderr,
            )
        try:
            lock.unlink()
        except OSError as error:
            warn(error, environment.name)
    return True


def prune(current: Path, keep: int) -> None:
    entries = candidates(current.parent)
    excess = len(entries) - keep
    for last_used, environment in entries:
        if excess <= 0:
            break
        if environment == current:
            continue
        try:
            excess -= int(evict_one(environment, last_used))
        except LockBusyError:
            continue
        except (OSError, ValueError) as error:
            warn(error, environment.name)


def evict(current: Path) -> None:
    """Try to trim the cache after a successful use."""
    try:
        keep = int(os.environ.get("CI_IMAGE_CACHE_KEEP", "8"))
        if keep < 0:
            raise ValueError("CI_IMAGE_CACHE_KEEP must be nonnegative")
        # Serialize the count and sweep so concurrent runs do not over-evict.
        with file_lock(
            current.parent / ".eviction.lock", fcntl.LOCK_EX | fcntl.LOCK_NB
        ):
            prune(current, keep)
    except LockBusyError:
        return
    except (OSError, ValueError) as error:
        warn(error)
