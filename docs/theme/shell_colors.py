"""Color the commands and options in the shell examples of the handbook.

Pygments knows only the words of the shell itself, so all of
`git clone --depth 1 URL` would have the color of plain text.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from pygments.filter import Filter
from pygments.token import Comment, Name, Text, Whitespace

WORDS = {Text, Name.Builtin}
# A command follows these, and also each new line.
BEFORE_A_COMMAND = {"|", "||", "&", "&&", ";", "(", "$(", "{"}
BEFORE_A_COMMAND |= {"if", "elif", "then", "else", "while", "until", "do"}
# These start the command that follows them.
STARTERS = {"sudo", "env", "exec", "time"}


class ShellColors(Filter):
    """Mark the first word of each command, and its options."""

    def filter(
        self, lexer: Any, stream: Iterable[tuple[Any, str]]
    ) -> Iterator[tuple[Any, str]]:
        command = new_word = True
        value_of_variable = False
        for kind, text in stream:
            if new_word and kind in WORDS:
                kind = _first_part(text, command)
            yield kind, text
            if _starts_command(kind, text):
                # A command can follow "{ ", but not the brace of a.{pem,key}.
                command, new_word = True, text != "{"
                value_of_variable = False
            elif kind in Whitespace or text == "\\\n":
                new_word, value_of_variable = True, False
            else:
                new_word = False
                value_of_variable = value_of_variable or text == "="
                if not value_of_variable and not _keeps_waiting(kind, text):
                    command = kind is Name.Function and text in STARTERS


def _first_part(text: str, command: bool) -> Any:
    if text.startswith("-") and text != "-":
        return Name.Attribute
    return Name.Function if command else Text


def _starts_command(kind: Any, text: str) -> bool:
    if kind in Whitespace or kind in Comment:
        return "\n" in text
    return kind is not Text and text in BEFORE_A_COMMAND


def _keeps_waiting(kind: Any, text: str) -> bool:
    """A command can still follow NAME=value and an option of sudo."""
    return kind is Name.Attribute or (
        kind is Name.Variable and not text.startswith("$")
    )


def on_config(config: Any) -> Any:
    """Use the colors for the blocks that start with ```sh or ```bash."""
    colors = {"lang": "bash", "options": {"filters": [ShellColors()]}}
    config.mdx_configs["pymdownx.highlight"] = {
        "extend_pygments_lang": [
            {"name": name, **colors} for name in ("sh", "bash")
        ]
    }
    return config
