"""Give a test a folder outside Git, and compare what is in it."""

from pathlib import Path
from unittest.mock import patch

from depositarai.operations.shared.paths import repository_root


def external_storage(root: Path):
    """Model a checkout beside the temporary folder when TMPDIR is inside it.

    Only enclosing checkout markers are absent. A Git repository created
    inside the fixture and all other path checks still use the real disk.
    """
    markers = {
        folder / ".git"
        for folder in root.parents
        if folder.is_relative_to(repository_root())
    }
    exists = Path.exists

    def present(path: Path, *, follow_symlinks: bool = True):
        if path in markers:
            return False
        return exists(path, follow_symlinks=follow_symlinks)

    return patch.object(Path, "exists", present)


def snapshot(root: Path):
    """Read every file below `root`, to compare it before and after."""
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
