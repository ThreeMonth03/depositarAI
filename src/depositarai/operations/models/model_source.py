"""Open private model folders through retained directory descriptors.

An allocated sticky, primary-group ancestor is an availability dependency, not
a model-content authority. Only an operator-owned 0700 source root may use that
exception; all files remain bound to reviewed sizes, ownership and SHA-256.
"""

from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path

from depositarai.pinned_directories import PinnedDirectories
from depositarai.private_files import directory_identity, is_private_directory

_NOT_OTHERS = (
    "It must belong to you or root, and chmod go-w keeps all others from "
    "changing it."
)


class ModelSourceError(ValueError):
    """A fixed, non-secret source or staging invariant failed."""


def _unsafe(code: str, path: Path, info: os.stat_result, rule: str):
    """Name the folder and its mode, so that its owner can repair it."""
    mode = f"{stat.S_IMODE(info.st_mode):04o}"
    return ModelSourceError(f"{code}: {path} has the mode {mode}. {rule}")


def _ancestor_policy(path: Path, info: os.stat_result, gid: int):
    """Return whether this ancestor needs the private allocated-root policy."""
    mode = stat.S_IMODE(info.st_mode)
    if not mode & 0o022:
        return False
    if info.st_uid == 0 and mode & stat.S_ISVTX:
        return False  # Preserve the reviewed root-owned /tmp-style exception.
    if (
        mode & stat.S_ISVTX
        and mode & 0o020
        and not mode & 0o002
        and info.st_gid == gid
    ):
        return True
    raise _unsafe("model_source_ancestor_unsafe", path, info, _NOT_OTHERS)


def _source_directory_policy(path: Path, info: os.stat_result):
    if info.st_uid not in {0, os.geteuid()} or info.st_mode & 0o022:
        raise _unsafe("model_source_directory_unsafe", path, info, _NOT_OTHERS)


def _private_directory_policy(path: Path, info: os.stat_result):
    if not is_private_directory(info):
        rule = "It must be yours, with the mode 0700."
        raise _unsafe("model_destination_directory_unsafe", path, info, rule)


class _PinnedRoot(PinnedDirectories):
    def __init__(self):
        super().__init__(ModelSourceError("model_source_directory_changed"))
        self.select(Path("/"), self.fds[0])

    def select(self, root: Path, fd: int):
        self.root, self.fd = root, fd
        self.directory_fds = {"": fd}

    def _open_relative_directory(
        self, parent: int, key: str, *, private: bool, create: bool
    ):
        """Retain an uncached child before checking its identity and policy."""
        path = self.root / key
        name = path.name
        try:
            named = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if not create:
                raise
            self.verify()
            os.mkdir(name, mode=0o700, dir_fd=parent)
            os.fsync(parent)
            named = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(named.st_mode):
            raise ModelSourceError("model_source_directory_unsafe")
        child, opened = self.open(name, parent)
        # `open` looks at the name again, so compare the first look as well.
        if directory_identity(named) != directory_identity(opened):
            raise self.changed
        _source_directory_policy(path, opened)
        if private:
            _private_directory_policy(path, opened)
        return child

    def relative_parent(
        self, relative: str, *, private: bool = False, create: bool = False
    ):
        """Retain every parent FD; private creation never repairs existing
        modes.
        """
        if (
            type(private) is not bool
            or type(create) is not bool
            or create
            and not private
        ):
            raise ModelSourceError("model_destination_creation_policy_invalid")
        if type(relative) is not str:
            raise ModelSourceError("model_source_relative_path_invalid")
        parts = Path(relative).parts
        if (
            not parts
            or Path(relative).is_absolute()
            or any(part in {".", ".."} for part in parts)
            or "\x00" in relative
        ):
            raise ModelSourceError("model_source_relative_path_invalid")
        if private:
            _private_directory_policy(self.root, os.fstat(self.fd))
        parent = self.fd
        prefix = []
        for name in parts[:-1]:
            self.verify()
            prefix.append(name)
            key = "/".join(prefix)
            if key in self.directory_fds:
                parent = self.directory_fds[key]
                if private:
                    _private_directory_policy(
                        self.root / key, os.fstat(parent)
                    )
                continue
            child = self._open_relative_directory(
                parent, key, private=private, create=create
            )
            self.directory_fds[key] = child
            parent = child
        self.verify()
        return parent, parts[-1]


@contextmanager
def open_source_root(path: str | Path):
    """Keep every no-follow ancestry FD pinned until the operation finishes."""
    if not isinstance(path, (str, Path)):
        raise ModelSourceError("model_source_root_path_invalid")
    root = Path(path)
    if (
        not root.is_absolute()
        or root == Path("/")
        or ".." in root.parts
        or "\x00" in str(root)
    ):
        raise ModelSourceError("model_source_root_path_invalid")
    gid = os.getegid()
    allocated = False
    *ancestors, leaf = root.parts[1:]
    with _PinnedRoot() as pinned:
        fd = pinned.fd
        path = Path("/")
        for name in ancestors:
            path /= name
            fd, opened = pinned.open(name, fd)
            pinned.verify()
            allocated = _ancestor_policy(path, opened, gid) or allocated
        fd, opened = pinned.open(leaf, fd)
        pinned.verify()
        _source_directory_policy(root, opened)
        if allocated and not is_private_directory(opened):
            raise ModelSourceError("model_source_allocated_root_not_private")
        pinned.select(root, fd)
        pinned.verify()
        yield pinned
        pinned.verify()


@contextmanager
def open_private_root(path: str | Path):
    """Retain an existing operator-owned 0700 store without changing it."""
    with open_source_root(path) as root:
        _private_directory_policy(root.root, os.fstat(root.fd))
        yield root


@contextmanager
def create_private_root(parent: str | Path, name: str):
    """Create only one new leaf through retained private-parent ancestry FDs.

    No existing root is adopted or overwritten. Partial roots remain on failure
    for explicit inspection, and every nested private parent is created with
    its own 0700 mkdir rather than pathlib's ambient-umask recursive defaults.
    """
    if (
        type(name) is not str
        or name in {"", ".", ".."}
        or any(character in name for character in "/\x00\r\n")
    ):
        raise ModelSourceError("model_destination_root_name_invalid")
    with open_source_root(parent) as source:
        _private_directory_policy(source.root, os.fstat(source.fd))
        source.verify()
        os.mkdir(name, mode=0o700, dir_fd=source.fd)
        os.fsync(source.fd)
        fd, opened = source.open(name, source.fd)
        _private_directory_policy(source.root / name, opened)
        source.select(source.root / name, fd)
        source.verify()
        yield source
