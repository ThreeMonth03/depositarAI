"""Find repeated YAML keys before a loader can discard the first value."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from yaml import MappingNode, Node


def _name(key: Node) -> str:
    import yaml

    # Helm converts YAML scalars to JSON object names before merging.
    if not isinstance(key, yaml.ScalarNode) or key.tag.endswith(":merge"):
        return str(key.value)
    value = yaml.SafeLoader("").construct_object(key)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def repeated_key(node: MappingNode) -> Node | None:
    """Return the last repeated key in a single mapping, before merging."""
    seen = set()
    repeated = None
    for key, _ in node.value:
        name = _name(key)
        if name in seen:
            repeated = key
        seen.add(name)
    return repeated
