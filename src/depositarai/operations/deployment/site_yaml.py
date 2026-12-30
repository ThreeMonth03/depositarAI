"""Check and read the settings of a site, before or without Helm."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from depositarai.site import safe_key
from depositarai.yaml_keys import repeated_key

if TYPE_CHECKING:
    from yaml import Node


class SiteYamlError(ValueError):
    """A setting would be lost or the file could not be read."""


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


def _location(
    file: str, path: str, key: Node, locations: dict[str, str] | None
) -> str:
    """Remember the line of a key by its path, such as page.title."""
    if isinstance(key.value, str):
        path = f"{path}.{key.value}".removeprefix(".")
        if locations is not None:
            locations[path] = f"{file}: line {key.start_mark.line + 1}"
    return path


def _check(file: str, root: Node, locations: dict[str, str] | None):
    import yaml

    # Aliases can point back to an ancestor. Check each mapping once, before
    # flattening merges, so an explicit override of an inherited key is legal.
    pending = [("", root)]
    seen = set()
    while pending:
        path, node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        if isinstance(node, yaml.MappingNode):
            key = repeated_key(node)
            if key is not None:
                line = key.start_mark.line + 1
                raise SiteYamlError(
                    f"{file}: line {line}: {safe_key(key.value)} "
                    "stands twice. Keep it once."
                )
            for key, value in reversed(node.value):
                below = _location(file, path, key, locations)
                pending.extend(((below, value), (below, key)))
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(
                (f"{path}[{index}]", item)
                for index, item in reversed(list(enumerate(node.value)))
            )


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
            key = f"{safe_key(second.value[0][0].value)}: "
        raise SiteYamlError(
            f"{file}: line {line}: {key}second document. Use one document."
        )
    return data


def _drop_blanks(values: dict[str, Any], path: str = ""):
    for name, value in [*values.items()]:
        place = f"{path}{name}"
        # Only this null has a meaning: a search without a language model.
        if value is None and place != "models.answer":
            del values[name]
        elif isinstance(value, dict):
            _drop_blanks(value, f"{place}.")


def normalize(values: dict[str, Any]):
    """Leave out each blank setting, and write the catalog in one form."""
    _drop_blanks(values)
    site = values.get("site")
    if not isinstance(site, dict):
        return
    site.setdefault("filter", "")
    site.setdefault("types", [])
    site.setdefault("fields", {})
    address = site.get("address")
    if isinstance(address, str) and address.startswith("https://"):
        host, slash, path = address[8:].partition("/")
        if host.isascii():
            site["address"] = (
                f"https://{host.lower()}{slash}{path}".removesuffix("/")
            )


def read_settings(file: Path) -> dict[str, Any]:
    """Read a site's file as install does, on a machine without Helm."""
    import yaml

    values = yaml.safe_load(checked_yaml(file)) or {}
    if not isinstance(values, dict):
        raise SiteYamlError(f"{file.name}: expected settings such as `site:`")
    normalize(values)
    return values
