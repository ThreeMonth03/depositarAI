"""Lexical relationships between validated operator paths."""

from pathlib import PurePath


def paths_overlap(left: PurePath, right: PurePath) -> bool:
    """Return whether either path is equal to or contains the other."""
    return left == right or left in right.parents or right in left.parents
