"""Read sealed files and authenticate their bytes on a single descriptor."""

import gzip
import hashlib
import os
import stat
import zlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Optional

from depositarai.private_files import (
    identity,
    is_private_directory,
    is_private_file,
    unchanged,
)

from .codec import RecordedEmbeddingIdentity, read_gzip_embedding_identity
from .errors import BundleError
from .layout import (
    ARTIFACT_NAMES,
    MANIFEST_NAME,
    MAX_ARTIFACT_COMPRESSED_BYTES,
    MAX_ARTIFACT_EXPANDED_BYTES,
    SOURCE_NAME,
)
from .policy import MAX_DOCUMENT_LINE_BYTES, MAX_DOCUMENTS


def check_directory(directory: Path) -> None:
    try:
        root = directory.lstat()
        names = set(os.listdir(str(directory)))
    except OSError:
        raise BundleError(
            "cannot inspect the catalog bundle directory"
        ) from None
    if not is_private_directory(root, 0o500) or names != set(
        ARTIFACT_NAMES + (MANIFEST_NAME,)
    ):
        raise BundleError("catalog bundle directory is not sealed")


def _open_sealed(path: Path, *, max_bytes: int) -> tuple[int, os.stat_result]:
    try:
        by_name = path.lstat()
    except OSError:
        raise BundleError("cannot inspect a sealed bundle file") from None
    if stat.S_ISLNK(by_name.st_mode):
        raise BundleError("sealed bundle files must not be symlinks")
    try:
        descriptor = os.open(
            str(path),
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0),
        )
    except OSError:
        raise BundleError("cannot open a sealed bundle file") from None
    try:
        metadata = os.fstat(descriptor)
        if (
            not is_private_file(metadata, (0o400, 0o600))
            or metadata.st_size < 1
            or metadata.st_size > max_bytes
            or identity(metadata) != identity(by_name)
        ):
            raise BundleError("sealed bundle file metadata is unsafe")
    except Exception:
        os.close(descriptor)
        raise
    else:
        return descriptor, metadata


def _assert_unchanged(
    path: Path, descriptor: int, initial: os.stat_result
) -> None:
    try:
        if unchanged(initial, descriptor, path):
            return
    except OSError:
        pass
    raise BundleError("sealed bundle file changed while reading")


def read_sealed_file(path: Path, *, max_bytes: int) -> bytes:
    descriptor, metadata = _open_sealed(path, max_bytes=max_bytes)
    try:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(
                descriptor, min(1024 * 1024, max_bytes + 1 - total)
            )
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise BundleError("sealed bundle file exceeded its byte cap")
        if total != metadata.st_size:
            raise BundleError("sealed bundle file size changed while reading")
        _assert_unchanged(path, descriptor, metadata)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _verify_sealed_digest(
    descriptor: int, *, expected_sha256: str, expected_bytes: int
) -> None:
    digest = hashlib.sha256()
    total_compressed = 0
    while True:
        chunk = os.read(descriptor, 1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
        total_compressed += len(chunk)
    if (
        total_compressed != expected_bytes
        or digest.hexdigest() != expected_sha256
    ):
        raise BundleError("sealed artifact digest differs from its manifest")


def _gzip_line_exceeds_bounds(
    line: bytes, expanded: int, records: int
) -> bool:
    return (
        len(line) > MAX_DOCUMENT_LINE_BYTES
        or expanded > MAX_ARTIFACT_EXPANDED_BYTES
        or records > MAX_DOCUMENTS
        or not line.endswith(b"\n")
        or line == b"\n"
        or b"\r" in line
    )


def _read_gzip_lines(descriptor: int) -> tuple[list[bytes], int]:
    os.lseek(descriptor, 0, os.SEEK_SET)
    duplicate = os.dup(descriptor)
    lines: list[bytes] = []
    expanded = 0
    try:
        with os.fdopen(duplicate, "rb", closefd=True) as raw:
            duplicate = -1
            with gzip.GzipFile(fileobj=raw, mode="rb") as stream:
                while True:
                    line = stream.readline(MAX_DOCUMENT_LINE_BYTES + 1)
                    if not line:
                        break
                    expanded += len(line)
                    if _gzip_line_exceeds_bounds(
                        line, expanded, len(lines) + 1
                    ):
                        raise BundleError(
                            "sealed gzip JSON Lines exceeds its bounds"
                        )
                    lines.append(line[:-1])
    except (gzip.BadGzipFile, EOFError, OSError, zlib.error):
        raise BundleError(
            "sealed artifact is not a valid bounded gzip stream"
        ) from None
    finally:
        if duplicate >= 0:
            os.close(duplicate)
    return lines, expanded


def read_artifact(
    path: Path, descriptor: Mapping[str, Any]
) -> tuple[list[bytes], Optional[RecordedEmbeddingIdentity]]:
    """Check the compressed bytes and expanded lines against the manifest."""
    expected_bytes = descriptor["bytes"]
    expected_digest = descriptor["sha256"]
    expected_expanded_bytes = descriptor["expanded_bytes"]
    expected_records = descriptor["records"]
    fd, metadata = _open_sealed(path, max_bytes=MAX_ARTIFACT_COMPRESSED_BYTES)
    try:
        if metadata.st_size != expected_bytes:
            raise BundleError(
                "sealed artifact compressed size differs from its manifest"
            )
        _verify_sealed_digest(
            fd,
            expected_sha256=expected_digest,
            expected_bytes=expected_bytes,
        )
        lines, expanded = _read_gzip_lines(fd)
        if (
            expanded != expected_expanded_bytes
            or len(lines) != expected_records
        ):
            raise BundleError(
                "sealed artifact expanded size or record count "
                "differs from its manifest"
            )
        embedding_identity = (
            read_gzip_embedding_identity(fd)
            if path.name == SOURCE_NAME
            else None
        )
        _assert_unchanged(path, fd, metadata)
        return lines, embedding_identity
    finally:
        os.close(fd)
