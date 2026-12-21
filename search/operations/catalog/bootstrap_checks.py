"""Validate and render files used by the isolated catalog bootstrap."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import NoReturn


def _pristine_failure(message: str) -> NoReturn:
    raise SystemExit(
        "Error: credential initialization state is not pristine: " + message
    )


def _pristine_entries(directory: Path) -> set[str]:
    try:
        return {entry.name for entry in directory.iterdir()}
    except OSError as error:
        _pristine_failure(f"cannot inspect {directory}: {error}")


def _verify_snapshot_directory(directory: Path) -> None:
    try:
        metadata = directory.lstat()
    except OSError as error:
        _pristine_failure(f"cannot inspect {directory}: {error}")
    if not stat.S_ISDIR(metadata.st_mode):
        _pristine_failure(
            f"the allowlisted snapshot entry is not a directory: {directory}"
        )


def _verify_pristine_inventory(
    name: str, actual: set[str], expected: set[str]
) -> None:
    if actual != expected:
        _pristine_failure(
            f"{name} entries changed "
            f"(extras={sorted(actual - expected)!r}, "
            f"missing={sorted(expected - actual)!r})"
        )


def _verify_pristine(arguments: list[str]) -> None:
    directory, uid = arguments
    root = Path(directory)
    operator_uid = int(uid)

    expected_root_entries = {
        ".depositar-catalog-root",
        "opensearch",
        "ollama",
        "state",
    }
    actual_root_entries = _pristine_entries(root)
    if ".snap" in actual_root_entries:
        _verify_snapshot_directory(root / ".snap")
        actual_root_entries.remove(".snap")
    _verify_pristine_inventory(
        "managed-root", actual_root_entries, expected_root_entries
    )

    expected_children = {
        "opensearch": {"data", "dictionary", "config"},
        "ollama": {"models"},
        "state": {"operations.lock"},
    }
    for relative, expected in expected_children.items():
        directory = root / relative
        _verify_pristine_inventory(
            str(directory), _pristine_entries(directory), expected
        )

    for relative in (
        "opensearch/data",
        "opensearch/dictionary",
        "opensearch/config",
        "ollama/models",
    ):
        directory = root / relative
        if _pristine_entries(directory):
            _pristine_failure(f"service state is not empty: {directory}")

    lock_file = root / "state" / "operations.lock"
    try:
        lock_metadata = lock_file.lstat()
    except OSError as error:
        _pristine_failure(f"cannot inspect {lock_file}: {error}")
    if (
        not stat.S_ISREG(lock_metadata.st_mode)
        or lock_metadata.st_uid != operator_uid
        or stat.S_IMODE(lock_metadata.st_mode) != 0o600
        or lock_metadata.st_nlink != 1
    ):
        _pristine_failure(f"operations lock metadata is unsafe: {lock_file}")


def _validate_users(arguments: list[str]) -> None:
    (source,) = arguments
    text = Path(source).read_text(encoding="utf-8")
    hashes = re.findall(
        r'^\s*hash:\s*"(\$2y\$12\$[./A-Za-z0-9]{53})"\s*$',
        text,
        re.MULTILINE,
    )
    if len(hashes) != 1:
        raise SystemExit(
            "Error: internal_users.yml must contain one BCrypt-12 hash"
        )


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate image metadata field")
        value[key] = item
    return value


def _validate_image(arguments: list[str]) -> None:
    try:
        image, expected_id, raw = arguments
        value = json.loads(raw, object_pairs_hook=_unique_object)
        if (
            type(value) is not dict
            or set(value) != {"id", "revision"}
            or value["revision"] != image.rsplit(":", 1)[1]
            or type(value["id"]) is not str
            or re.fullmatch(r"sha256:[0-9a-f]{64}", value["id"]) is None
            or value["id"] != expected_id
        ):
            raise ValueError("unqualified image")
    except (ValueError, TypeError):
        raise SystemExit(
            "Error: password-hash image provenance mismatch"
        ) from None
    print(value["id"])


def _render_users(arguments: list[str]) -> None:
    source, destination, admin_hash = arguments
    text = Path(source).read_text(encoding="utf-8")
    if text.count("__ADMIN_HASH__") != 1:
        raise SystemExit("invalid internal_users.yml template placeholder")
    text = text.replace("__ADMIN_HASH__", admin_hash)
    Path(destination).write_text(text, encoding="utf-8")


def _model_directories(expected_files: set[str]) -> set[str]:
    directories = {"."}
    for name in expected_files:
        for parent in Path(name).parents:
            directories.add(parent.as_posix())
    return directories


def _verify_model_directory(directory: Path, uid: int) -> None:
    metadata = directory.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != uid
        or stat.S_IMODE(metadata.st_mode) != 0o700
    ):
        raise SystemExit(
            f"Error: unsafe directory in catalog model tree: {directory}"
        )


def _model_entry_is_directory(
    metadata: os.stat_result, relative: str, uid: int
) -> bool:
    if stat.S_ISLNK(metadata.st_mode):
        raise SystemExit(
            f"Error: symlink is forbidden in catalog model tree: {relative}"
        )
    if stat.S_ISDIR(metadata.st_mode):
        return True
    if not stat.S_ISREG(metadata.st_mode):
        raise SystemExit(
            "Error: special file is forbidden in catalog model tree: "
            + relative
        )
    if (
        metadata.st_uid != uid
        or stat.S_IMODE(metadata.st_mode) != 0o400
        or metadata.st_nlink != 1
    ):
        raise SystemExit(
            f"Error: unsafe file in catalog model tree: {relative}"
        )
    return False


def _verify_model_tree(arguments: list[str]) -> None:
    directory, uid, *files = arguments
    root, operator_uid = Path(directory), int(uid)
    expected_files = set(files)
    expected_directories = _model_directories(expected_files)
    actual_files: set[str] = set()
    actual_directories = {"."}
    stack = [root]
    while stack:
        directory = stack.pop()
        _verify_model_directory(directory, operator_uid)
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                relative = path.relative_to(root).as_posix()
                metadata = entry.stat(follow_symlinks=False)
                if _model_entry_is_directory(metadata, relative, operator_uid):
                    actual_directories.add(relative)
                    stack.append(path)
                else:
                    actual_files.add(relative)

    if (
        actual_directories != expected_directories
        or actual_files != expected_files
    ):
        extras = sorted(
            (actual_directories - expected_directories)
            | (actual_files - expected_files)
        )
        missing = sorted(
            (expected_directories - actual_directories)
            | (expected_files - actual_files)
        )
        raise SystemExit(
            "Error: catalog model tree is not exact; "
            f"extras={extras!r}, missing={missing!r}"
        )


def _private_directory(arguments: list[str]) -> None:
    path, uid_text = arguments
    uid = int(uid_text)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
    )
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISDIR(opened.st_mode) or opened.st_uid != uid:
            raise SystemExit(f"Error: private catalog path is unsafe: {path}")
        os.fchmod(descriptor, 0o700)
        current = os.lstat(path)
        if (
            stat.S_ISLNK(current.st_mode)
            or not stat.S_ISDIR(current.st_mode)
            or (current.st_dev, current.st_ino)
            != (opened.st_dev, opened.st_ino)
            or current.st_uid != uid
            or stat.S_IMODE(current.st_mode) != 0o700
        ):
            raise SystemExit(
                "Error: private catalog path changed during convergence: "
                + path
            )
    finally:
        os.close(descriptor)


def main(arguments: list[str]) -> None:
    command, *values = arguments
    handlers = {
        "pristine-state": _verify_pristine,
        "validate-users": _validate_users,
        "validate-image": _validate_image,
        "render-users": _render_users,
        "verify-model-tree": _verify_model_tree,
        "private-directory": _private_directory,
    }
    handlers[command](values)


if __name__ == "__main__":
    main(sys.argv[1:])
