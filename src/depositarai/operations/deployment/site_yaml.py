"""Check the structure of site settings before Helm merges their values."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from depositarai.yaml_keys import repeated_key

if TYPE_CHECKING:
    from yaml import Node


class SiteYamlError(ValueError):
    """A setting would be lost or the file could not be read."""


def _name(node: Node) -> str:
    # A complex key or a pasted URL can contain private data.
    name = node.value
    if isinstance(name, str) and re.fullmatch(r"[\w.-]{1,64}", name):
        return name
    return "key"


def _check_choices(file: str, data: bytes):
    import yaml

    blank = object()

    class Loader(yaml.SafeLoader):
        def construct_object(self, node: Node, deep: bool = False):
            # Preserve the distinction through aliases and merge overrides.
            if node.tag == "tag:yaml.org,2002:null" and not node.value:
                return blank
            return super().construct_object(node, deep)

    values = yaml.load(data, Loader=Loader)
    if not isinstance(values, dict):
        return
    models = values.get("models")
    if isinstance(models, dict) and models.get("answer") is blank:
        raise SiteYamlError(
            f"{file}: models.answer is blank. "
            "Write null to disable it or remove it for the default."
        )


def _location(file: str, key: Node, locations: dict[str, str] | None):
    if locations is not None and isinstance(key.value, str):
        line = key.start_mark.line + 1
        locations[key.value] = f"{file}: line {line}"


def _check(file: str, root: Node, locations: dict[str, str] | None):
    import yaml

    # Aliases can point back to an ancestor. Check each mapping once, before
    # flattening merges, so an explicit override of an inherited key is legal.
    pending = [root]
    seen = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        if isinstance(node, yaml.MappingNode):
            key = repeated_key(node)
            if key is not None:
                line = key.start_mark.line + 1
                raise SiteYamlError(
                    f"{file}: line {line}: {_name(key)} stands twice. "
                    "Keep it once."
                )
            for key, value in reversed(node.value):
                _location(file, key, locations)
                pending.extend((value, key))
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(reversed(node.value))


def checked_yaml(
    path: Path, *, locations: dict[str, str] | None = None
) -> bytes:
    """Return the checked bytes without interpreting the values."""
    import yaml

    file = path.name
    try:
        data = path.read_bytes()
        documents = yaml.compose_all(data, Loader=yaml.SafeLoader)
        first = next(documents, None)
        if first is not None:
            _check(file, first, locations)
        second = next(documents, None)
        if second is None:
            _check_choices(file, data)
    except OSError:
        raise SiteYamlError(f"{file}: use a readable file.") from None
    except SiteYamlError:
        raise
    except (
        yaml.YAMLError,
        RecursionError,
        ValueError,
        TypeError,
        OverflowError,
        KeyError,
    ) as error:
        mark = getattr(error, "problem_mark", None)
        line = f"line {mark.line + 1}: " if mark else ""
        raise SiteYamlError(
            f"{file}: {line}invalid YAML. Check the syntax."
        ) from None
    if second is not None:
        line = second.start_mark.line + 1
        if isinstance(second, yaml.ScalarNode) and not second.value:
            # The empty scalar is marked after the document separator.
            starts = (
                event
                for event in yaml.parse(data)
                if isinstance(event, yaml.DocumentStartEvent)
            )
            next(starts)
            line = next(starts).start_mark.line + 1
        key = ""
        if isinstance(second, yaml.MappingNode) and second.value:
            key = f"{_name(second.value[0][0])}: "
        raise SiteYamlError(
            f"{file}: line {line}: {key}second document. Use one document."
        )
    return data
