"""Checkout anchors and relationships between validated operator paths."""

from pathlib import Path, PurePath

from search import __file__ as _package_file


def package_parent() -> Path:
    """Return the directory containing the installed search package."""
    return Path(_package_file).resolve().parent.parent


def repository_root() -> Path:
    """Return the source checkout root for repository-relative assets."""
    # The package is directly inside the checkout in the current layout.
    return package_parent()


def paths_overlap(left: PurePath, right: PurePath) -> bool:
    """Return whether either path is equal to or contains the other."""
    return left == right or left in right.parents or right in left.parents
