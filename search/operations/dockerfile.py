"""Read the literal base stages owned by a Dockerfile."""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
PIN = re.compile(
    r"(?P<repository>[a-z0-9][a-z0-9._/-]*(?::\d+/[a-z0-9][a-z0-9._/-]*)?):"
    r"[\w][\w.-]*@sha256:[0-9a-f]{64}"
)
FROM = re.compile(
    r"(?:--platform=[^\s]+\s+)?(\S+)(?:\s+AS\s+([\w.-]+))?",
    re.IGNORECASE,
)
HEREDOC = re.compile(
    r"(?:^|\s|\d)<<(-?)(?:'([^']+)'|\"([^\"]+)\"|([\w.-]+))(?=\s|$)"
)


class Instruction(NamedTuple):
    number: int
    command: str
    arguments: str
    heredocs: tuple[int, ...]


def instructions(source: str):
    """Read logical instructions, skipping comments and heredoc bodies."""
    lines = iter(enumerate(source.splitlines(), 1))
    for number, line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        while line.endswith("\\"):
            line = line[:-1] + next(
                (
                    row
                    for _, row in lines
                    if row.strip() and not row.lstrip().startswith("#")
                ),
                "",
            )
        command, *arguments = line.split(None, 1)
        command = command.upper()
        argument = arguments[0] if arguments else ""
        lengths = (
            _heredoc_lengths(lines, argument)
            if command in {"RUN", "COPY", "ADD"}
            else ()
        )
        yield Instruction(number, command, argument, lengths)


def _heredoc_lengths(lines, arguments):
    lengths = []
    for match in HEREDOC.finditer(arguments):
        strip_tabs, *choices = match.groups()
        end = next(choice for choice in choices if choice is not None)
        for count, (_, row) in enumerate(lines):
            if (row.lstrip("\t") if strip_tabs else row) == end:
                lengths.append(count)
                break
        else:
            raise ValueError("dockerfile_heredoc_invalid")
    return tuple(lengths)


class Stage(NamedTuple):
    image: str
    alias: str
    line: int


def from_stages(source: str) -> tuple[Stage, ...]:
    """Return FROM references in order, including internal stages."""
    stages = []
    for instruction in instructions(source):
        if instruction.command != "FROM":
            continue
        match = FROM.fullmatch(instruction.arguments)
        if match is None:
            raise ValueError("dockerfile_from_invalid")
        image, alias = match.groups()
        stages.append(Stage(image, (alias or "").lower(), instruction.number))
    return tuple(stages)


def base(path: str, alias: str) -> str:
    """Resolve a named external base from a checkout-relative Dockerfile."""
    (stage,) = (
        stage
        for stage in from_stages((ROOT / path).read_text())
        if stage.alias == alias and PIN.fullmatch(stage.image)
    )
    return stage.image


if __name__ == "__main__":
    import sys

    print(base(*sys.argv[1:]))
