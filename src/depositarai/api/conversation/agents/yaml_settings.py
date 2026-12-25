"""Read an operator's settings without losing repeated keys."""

from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from depositarai.api.conversation.wire.agent_settings import SettingsError


class Loader(yaml.SafeLoader):
    """Refuse a key that stands twice. YAML would drop the first one."""

    def construct_document(self, node: yaml.Node):
        self.rows = node.value if isinstance(node, yaml.SequenceNode) else []
        return super().construct_document(node)

    def _place(self, line: int):
        place = ""
        for number, row in enumerate(self.rows, 1):
            if row.start_mark.line > line:
                break
            place = f"row {number}: "
            if isinstance(row, yaml.MappingNode):
                for key, value in row.value:
                    if key.value == "id" and isinstance(
                        value, yaml.ScalarNode
                    ):
                        place += f"{value.value}: "
                        break
        return place

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False):
        names = Counter(str(key.value) for key, _ in node.value)
        for key, _ in reversed(node.value):
            if names[str(key.value)] > 1:
                raise SettingsError(
                    f"{self._place(key.start_mark.line)}"
                    f"line {key.start_mark.line + 1}: {key.value} stands "
                    "twice. Put everything below the first one"
                )
        return super().construct_mapping(node, deep)


def read_yaml(
    path: Path,
    form: type,
    loader: type[Loader] = Loader,
):
    """:param form: the Python type that the file has to contain."""
    try:
        value: Any = loader(path.read_text(encoding="utf-8")).get_single_data()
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
    if type(value) is not form:
        expected = "a list" if form is list else "names, each with a colon"
        raise SettingsError(f"{path.name}: expected {expected}")
    return value
