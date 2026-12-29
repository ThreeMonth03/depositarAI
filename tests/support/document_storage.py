"""Provide temporary storage for tests that need a folder outside Git."""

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
