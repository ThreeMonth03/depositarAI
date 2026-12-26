"""Read an operator's settings without losing repeated keys."""

from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from depositarai.api.conversation.wire.agent_settings import SettingsError


class Loader(yaml.SafeLoader):
    """Refuse a key that stands twice. YAML would drop the first one."""

    flow = False

    def construct_document(self, node: yaml.Node):
        self.rows = []
        if self.flow and isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if key.value in (
                    "message",
                    "literal",
                    "summary",
                ) and isinstance(value, yaml.SequenceNode):
                    self.rows.extend(
                        (f"{key.value}: ", n, row)
                        for n, row in enumerate(value.value, 1)
                    )
        return super().construct_document(node)

    def _place(self, node: yaml.Node):
        line = f"line {node.start_mark.line + 1}: "
        for section, number, row in self.rows:
            if (
                row.start_mark.index
                <= node.start_mark.index
                < row.end_mark.index
            ):
                return f"{section}row {number}: {line}", row
        return line, None

    def construct_object(self, node: yaml.Node, deep: bool = False):
        try:
            return super().construct_object(node, deep)
        except (KeyError, ValueError, TypeError, OverflowError) as error:
            place, row = self._place(node)
            raise SettingsError(
                f"{place}{self._field(row, node)}: use a valid YAML value "
                f"({type(error).__name__})"
            ) from None

    def _field(self, row: yaml.Node | None, node: yaml.Node):
        if isinstance(row, yaml.MappingNode):
            for key, value in row.value:
                if key.value in ("id", "entry", "class", "next") and (
                    value.start_mark.index
                    <= node.start_mark.index
                    < value.end_mark.index
                ):
                    return key.value
        return "key"

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False):
        names = Counter(str(key.value) for key, _ in node.value)
        for key, _ in reversed(node.value):
            if names[str(key.value)] > 1:
                place, row = self._place(key)
                name = key.value
                if self.flow and name not in (
                    "message",
                    "literal",
                    "summary",
                    "id",
                    "entry",
                    "class",
                    "next",
                ):
                    name = self._field(row, key)
                raise SettingsError(
                    f"{place}{name} stands twice. "
                    "Put everything below the first one"
                )
        return super().construct_mapping(node, deep)


def read_yaml(
    path: Path,
    form: type | None,
    loader: type[Loader] = Loader,
):
    """:param form: the Python type that the file has to contain."""
    try:
        reader = loader(path.read_text(encoding="utf-8"))
        reader.flow = path.name == "flow.yaml"
        value: Any = reader.get_single_data()
    except SettingsError as error:
        raise SettingsError(f"{path.name}: {error}") from None
    except (OSError, UnicodeError) as error:
        raise SettingsError(
            f"can't read {path.name}: {type(error).__name__}"
        ) from None
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        line = f"line {mark.line + 1}: " if mark else ""
        raise SettingsError(
            f"{path.name}: {line}this is not YAML. Check the indentation, "
            "and put "
            "a text with a colon or a # in quotes"
        ) from None
    except (TypeError, ValueError, OverflowError, RecursionError) as error:
        raise SettingsError(
            f"{path.name}: use ordinary YAML keys and values "
            f"({type(error).__name__})"
        ) from None
    if form is not None and type(value) is not form:
        expected = "a list" if form is list else "names, each with a colon"
        raise SettingsError(f"{path.name}: expected {expected}")
    return value
