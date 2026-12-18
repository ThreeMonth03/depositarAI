"""Read bounded private operator configuration and validate its paths."""

import json
import os
import stat
from pathlib import Path

from search.operations.shared.paths import paths_overlap

MAX_CONFIG_BYTES = 16 * 1024


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("product_config_duplicate_key")
        result[key] = value
    return result


def reject_symlinks(path: Path) -> None:
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise ValueError("product_path_symlink")


def root_path(raw, *, repo_root: Path, home: Path, inspect=True) -> Path:
    if type(raw) is not str or not raw or any(c in raw for c in "\x00\r\n,"):
        raise ValueError("product_path_invalid")
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("product_path_not_absolute")
    if path in (Path("/"), home) or paths_overlap(path, repo_root):
        raise ValueError("product_path_not_dedicated")
    if inspect:
        reject_symlinks(path)
    return path


def directory(path: Path, uid: int, *, private: bool) -> None:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid not in ({uid} if private else {0, uid})
        or info.st_mode & 0o022
        or (private and stat.S_IMODE(info.st_mode) != 0o700)
    ):
        raise ValueError("product_directory_unsafe")


def read_product_document(path, *, uid=None):
    """Read the same operator-owned configuration used by product commands."""
    uid = os.geteuid() if uid is None else uid
    path = Path(path).absolute()
    reject_symlinks(path)
    fd = os.open(
        path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    )
    try:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != uid
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or not 1 <= before.st_size <= MAX_CONFIG_BYTES
        ):
            raise ValueError("product_config_file_unsafe")
        raw = os.read(fd, MAX_CONFIG_BYTES + 1)
        after = os.fstat(fd)
        fields = (
            "st_dev",
            "st_ino",
            "st_mode",
            "st_uid",
            "st_gid",
            "st_nlink",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if len(raw) != before.st_size or any(
            getattr(before, field) != getattr(after, field) for field in fields
        ):
            raise ValueError("product_config_changed")
    finally:
        os.close(fd)
    try:
        value = json.loads(raw, object_pairs_hook=_strict_object)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("product_config_json_invalid") from error
    return path, value
