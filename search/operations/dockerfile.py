"""Read the literal base stages owned by a Dockerfile."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
PIN = re.compile(
    r"(?P<repository>[a-z0-9][a-z0-9._/-]*(?::\d+/[a-z0-9][a-z0-9._/-]*)?):"
    r"[\w][\w.-]*@sha256:[0-9a-f]{64}"
)
FROM = re.compile(
    r"(\S+)(?:\s+AS\s+([\w.-]+))?",
    re.IGNORECASE,
)
HEREDOC = re.compile(
    r"(?:^|\s|\d)<<(?!<)(-?)(?:'([^']+)'|\"([^\"]+)\"|([\w.-]+))(?=\s|$)"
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


def external_stages(source: str) -> tuple[Stage, ...]:
    """Require distinct pinned external bases and valid earlier stage refs."""
    if re.search(r"^\s*#\s*escape\s*=", source, re.I | re.M):
        raise ValueError("dockerfile_escape_invalid")
    stages = set()
    images = set()
    external = []
    for stage in from_stages(source):
        if stage.alias and stage.alias in stages:
            raise ValueError("dockerfile_stage_duplicate")
        if stage.image != "scratch" and stage.image.lower() not in stages:
            if PIN.fullmatch(stage.image) is None:
                raise ValueError("dockerfile_base_invalid")
            if not stage.alias.endswith("-base") or stage.image in images:
                raise ValueError("dockerfile_base_owner_invalid")
            images.add(stage.image)
            external.append(stage)
        if stage.alias:
            stages.add(stage.alias)
    return tuple(external)


_COPY_FLAG = re.compile(r"--([a-z-]+)=([^\s]+)\s+")
_LOCAL_PATH = re.compile(r"[.a-zA-Z0-9_/-]+")


def _copy_sources(arguments, stages):
    flags = {}
    while match := _COPY_FLAG.match(arguments):
        name, value = match.groups()
        if name in flags or name not in {"chown", "chmod", "from"}:
            raise ValueError("dockerfile_copy_flag_invalid")
        arguments = arguments[match.end() :]
        flags[name] = value
    if "from" in flags and flags["from"].lower() not in stages:
        raise ValueError("dockerfile_copy_stage_invalid")
    parts = (
        json.loads(arguments)
        if arguments.startswith("[")
        else shlex.split(arguments, comments=False)
    )
    if (
        not isinstance(parts, list)
        or len(parts) < 2
        or any(not isinstance(part, str) for part in parts)
    ):
        raise ValueError("dockerfile_copy_invalid")
    return () if "from" in flags else parts[:-1]


def _declared(source, inputs):
    # The declared inventory already restricts the context. Directory copies
    # select its descendants, and COPY . selects that complete inventory.
    path = source.removeprefix("./").strip("/")
    if source in {".", "./"}:
        return bool(inputs)
    if ".." in path.split("/") or _LOCAL_PATH.fullmatch(path) is None:
        return False
    return path in inputs or any(
        item.startswith(path + "/") for item in inputs
    )


def check_copy_sources(source: str, inputs) -> None:
    """Require context COPY and ADD sources to resolve within the inventory."""
    stages = {stage.alias for stage in from_stages(source) if stage.alias}
    for row in instructions(source):
        if row.command in {"COPY", "ADD"} and not row.heredocs:
            if any(
                not _declared(path, inputs)
                for path in _copy_sources(row.arguments, stages)
            ):
                raise ValueError("dockerfile_copy_input_unreviewed")
        elif row.command in {"COPY", "ADD", "ONBUILD"}:
            raise ValueError("dockerfile_copy_invalid")


if __name__ == "__main__":
    import sys

    print(base(*sys.argv[1:]))
