"""Shared Linux private-state IO for cache, lifecycle receipts and catalog
plans.

File modes are caller policy. All paths are opened without following links;
regular-file reads are bounded/nonblocking, and publication fsyncs the
directory. Recovery preserves the published record and can remove its
temporary name.
"""

from __future__ import annotations

import fcntl
import os
import re
import uuid
from collections.abc import Callable, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from depositarai.private_files import (
    DIRECTORY,
    directory_identity,
    identity,
    is_private_directory,
    is_private_file,
    open_directory_path,
    unchanged,
)
from depositarai.serialization import canonical_json as canonical
from depositarai.serialization import strict_json

RECORD_TEMP = re.compile(r"\.record-[0-9a-f]{32}")


def _name(name: str):
    if (
        type(name) is not str
        or name in {"", ".", ".."}
        or "/" in name
        or "\x00" in name
    ):
        raise ValueError("private_io_name_invalid")


def read_file(
    parent_fd: int,
    name: str,
    *,
    mode: int,
    max_bytes: int,
    allow_empty: bool = False,
):
    """Read one operator-owned, single-link regular file and detect
    replacement.
    """
    return _read_file(
        parent_fd, name, mode, max_bytes, allow_empty=allow_empty
    )


def _read_file(
    parent_fd: int,
    name: str,
    mode: int,
    max_bytes: int,
    *,
    allow_empty: bool = False,
    links: int = 1,
):
    _name(name)
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("private_io_byte_limit_invalid")
    fd = os.open(
        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd
    )
    try:
        before = os.fstat(fd)
        if not is_private_file(before, (mode,), links):
            raise ValueError("private_io_file_unsafe")
        if not (0 if allow_empty else 1) <= before.st_size <= max_bytes:
            raise ValueError("private_io_file_size_invalid")
        chunks, size = [], 0
        while size <= max_bytes:
            part = os.read(fd, min(65536, max_bytes + 1 - size))
            if not part:
                break
            chunks.append(part)
            size += len(part)
        # Callers treat a record that is gone as missing, not as changed.
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if size != before.st_size or not unchanged(
            before, fd, name, dir_fd=parent_fd
        ):
            raise ValueError("private_io_file_changed")
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_recoverable_json(
    parent_fd: int,
    name: str,
    *,
    max_bytes: int,
    verify: Callable[[Any], None] | None = None,
):
    """Read a private record and optionally finish an interrupted publish.

    The caller holds the record writer's lock. Passing a verifier enables
    repair after it confirms ownership and validates the recovered record.
    """
    try:
        raw = read_file(parent_fd, name, mode=0o600, max_bytes=max_bytes)
    except ValueError:
        return _recover_json(parent_fd, name, max_bytes, verify)
    return strict_json(raw)


# A crash between link and unlink leaves two names for one record.
# Ordinary reads require one link. Here both names must identify the same
# file and yield the same bytes. Only a successful verifier lets us remove
# the temporary name.
def _recover_json(
    parent_fd: int,
    name: str,
    max_bytes: int,
    verify: Callable[[Any], None] | None,
):
    def info(entry: str):
        return identity(
            os.stat(entry, dir_fd=parent_fd, follow_symlinks=False)
        )

    expected = info(name)
    raw = _read_file(parent_fd, name, 0o600, max_bytes, links=2)
    aliases = [
        entry
        for entry in os.listdir(parent_fd)
        if RECORD_TEMP.fullmatch(entry) and info(entry) == expected
    ]
    if len(aliases) != 1:
        raise ValueError("private_io_file_unsafe")
    alias = aliases[0]
    if (
        raw != _read_file(parent_fd, alias, 0o600, max_bytes, links=2)
        or info(name) != expected
        or info(alias) != expected
    ):
        raise ValueError("private_io_file_changed")
    value = strict_json(raw)
    if verify is not None:
        verify(value)
        if info(name) != expected or info(alias) != expected:
            raise ValueError("private_io_file_changed")
        os.unlink(alias, dir_fd=parent_fd)
        os.fsync(parent_fd)
    return value


def write_json(
    parent_fd: int,
    name: str,
    value: Mapping[str, Any],
    *,
    replace: bool = False,
    max_bytes: int,
):
    """Publish a private JSON record durably; refuse overwrite unless
    explicit.
    """
    _name(name)
    write_file(
        parent_fd, name, canonical(value), replace=replace, max_bytes=max_bytes
    )


def write_file(
    parent_fd: int,
    name: str,
    encoded: bytes,
    *,
    replace: bool = False,
    max_bytes: int,
):
    """Publish bounded raw bytes with the same private, durable no-clobber
    policy.
    """
    _name(name)
    if (
        type(encoded) is not bytes
        or type(max_bytes) is not int
        or not 1 <= len(encoded) <= max_bytes
    ):
        raise ValueError("private_io_record_size_invalid")
    if replace:
        with suppress(FileNotFoundError):
            read_file(parent_fd, name, mode=0o600, max_bytes=max_bytes)
    temporary = ".record-" + uuid.uuid4().hex
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=parent_fd,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(
                temporary, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd
            )
        else:
            os.link(
                temporary,
                name,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
                follow_symlinks=False,
            )
            os.unlink(temporary, dir_fd=parent_fd)
        os.fsync(parent_fd)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=parent_fd)


def open_directory(
    path: str | Path, *, mode: int = 0o700, create: bool = False
):
    """Walk using stable directory descriptors, creating at most one leaf."""
    path = Path(path)
    if (
        path.anchor != "/"
        or path == Path("/")
        or ".." in path.parts
        or path.resolve() != path
    ):
        raise ValueError("private_io_directory_path_unsafe")
    if create:
        parent_fd = open_directory_path(path.parent)
        try:
            try:
                os.mkdir(path.name, mode=mode, dir_fd=parent_fd)
                os.fsync(parent_fd)
            except FileExistsError:
                pass
            fd = os.open(path.name, DIRECTORY, dir_fd=parent_fd)
        finally:
            os.close(parent_fd)
    else:
        fd = open_directory_path(path)
    try:
        verify_directory(fd, path, mode=mode)
        result, fd = fd, None
        return result
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def opened_directory(
    path: str | Path, *, mode: int = 0o700, create: bool = False
):
    """Open a private directory for one block, and then close it."""
    fd = open_directory(path, mode=mode, create=create)
    try:
        yield fd
    finally:
        os.close(fd)


def open_child_directory(parent_fd: int, name: str, *, create: bool = False):
    """Open a private child using an already trusted, retained parent FD."""
    _name(name)
    if create:
        os.mkdir(name, mode=0o700, dir_fd=parent_fd)
        os.fsync(parent_fd)
    fd = os.open(name, DIRECTORY, dir_fd=parent_fd)
    try:
        actual = os.fstat(fd)
        named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if not is_private_directory(actual) or (
            directory_identity(actual) != directory_identity(named)
        ):
            raise ValueError("private_io_directory_unsafe")
        result, fd = fd, None
        return result
    finally:
        if fd is not None:
            os.close(fd)


def verify_directory(fd: int, path: str | Path, *, mode: int = 0o700):
    """Reject writes through an FD whose configured directory was replaced."""
    actual, named = os.fstat(fd), Path(path).lstat()
    if not is_private_directory(actual, mode):
        raise ValueError("private_io_directory_unsafe")
    if directory_identity(actual) != directory_identity(named):
        raise ValueError("private_io_directory_changed")


@contextmanager
def lock_file(
    parent_fd: int,
    name: str,
    *,
    busy: Exception,
    unsafe: Exception,
    changed: Exception,
    create: bool = True,
    shared: bool = False,
):
    """Hold a private lock file, so that one process works in its folder.

    Readers can share the lock, but they never create it. Raise `busy`,
    `unsafe` or `changed` for the caller. The yielded function checks that no
    other file took the name of the held one. A block that succeeds ends with
    the same check.
    """
    access = os.O_RDONLY if shared else os.O_RDWR
    if create and not shared:
        access |= os.O_CREAT
    fd = os.open(
        name, access | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent_fd
    )
    errors = {"busy": busy, "unsafe": unsafe, "changed": changed}
    with hold_lock(fd, parent_fd, name, shared=shared, **errors) as verify:
        yield verify


@contextmanager
def hold_lock(
    fd: int,
    parent_fd: int,
    name: str,
    *,
    busy: Exception,
    unsafe: Exception,
    changed: Exception,
    shared: bool = False,
):
    """Lock a file that the caller opened, and close it afterwards."""
    try:
        before = os.fstat(fd)
        if not is_private_file(before):
            raise unsafe
        try:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            raise busy from None

        def verify():
            try:
                same = unchanged(before, fd, name, dir_fd=parent_fd)
            except OSError:
                same = False
            if not same:
                raise changed

        verify()
        yield verify
        verify()
    finally:
        os.close(fd)


@contextmanager
def locked_directory(path: str | Path):
    """Hold a private directory itself, so that one process works in it."""
    with opened_directory(path) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        verify_directory(fd, path)
        yield fd
