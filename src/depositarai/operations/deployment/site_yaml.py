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


def _check_answer(file: str, root: Node):
    import yaml

    if not isinstance(root, yaml.MappingNode):
        return
    models = next((v for k, v in root.value if k.value == "models"), None)
    if not isinstance(models, yaml.MappingNode):
        return
    # Only the nodes distinguish a blank from a deliberate YAML null.
    for key, value in models.value:
        if (
            key.value == "answer"
            and value.tag == "tag:yaml.org,2002:null"
            and value.start_mark.index == value.end_mark.index
        ):
            line = key.start_mark.line + 1
            raise SiteYamlError(
                f"{file}: line {line}: models.answer is blank. "
                "Write null to disable it or remove it for the default."
            )


def _check(file: str, root: Node):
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
                pending.extend((value, key))
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(reversed(node.value))


def checked_yaml(path: Path) -> bytes:
    """Return the checked bytes without interpreting the values."""
    import yaml

    file = path.name
    try:
        data = path.read_bytes()
        documents = yaml.compose_all(data, Loader=yaml.SafeLoader)
        first = next(documents, None)
        if first is not None:
            _check(file, first)
            _check_answer(file, first)
        second = next(documents, None)
    except OSError:
        raise SiteYamlError(f"{file}: use a readable file.") from None
    except (yaml.YAMLError, RecursionError, UnicodeError) as error:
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
