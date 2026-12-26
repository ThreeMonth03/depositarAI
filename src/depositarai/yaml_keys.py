"""Find repeated YAML keys before a loader can discard the first value."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from yaml import MappingNode, Node


def repeated_key(node: MappingNode) -> Node | None:
    """Return the last repeated key in a single mapping, before merging."""
    names = Counter(str(key.value) for key, _ in node.value)
    for key, _ in reversed(node.value):
        if names[str(key.value)] > 1:
            return key
    return None
