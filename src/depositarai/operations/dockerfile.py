"""Read the literal base stages owned by a Dockerfile."""

from __future__ import annotations

import csv
import json
import re
import shlex
from collections.abc import Collection, Iterator, Set
from typing import NamedTuple

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
PIN = re.compile(
    r"(?P<repository>[a-z0-9][a-z0-9._/-]*(?::\d+/[a-z0-9][a-z0-9._/-]*)?):"
    r"[\w][\w.-]*@sha256:[0-9a-f]{64}"
)
FROM = re.compile(
    r"(\S+)(?:\s+AS\s+([\w.-]+))?",
    re.IGNORECASE,
)
_CONTINUATION = re.compile(r"\\[ \t]*$")
# Keep quotes and escapes attached to their word when looking for a marker.
_SHELL_WORD = re.compile(
    r"""(?:[^\s'"\\]|\\(?:.|$)|'[^']*(?:'|$)|"(?:[^"\\]|\\(?:.|$))*(?:"|$))+"""
)
_HEREDOC = re.compile(r"[0-9]*<<(-?)([^<]*)")


class Instruction(NamedTuple):
    number: int
    command: str
    arguments: str
    heredocs: tuple[int, ...]


def instructions(source: str):
    """Read logical instructions, skipping comments and heredoc bodies."""
    lines = enumerate((row.rstrip("\r") for row in source.split("\n")), 1)
    for number, line in lines:
        line = line.lstrip()
        if not line or line.startswith("#"):
            continue
        line = _join_continuations(line, lines)
        command, *arguments = line.split(None, 1)
        command = command.upper()
        argument = arguments[0] if arguments else ""
        lengths = (
            _heredoc_lengths(lines, argument)
            if command in {"RUN", "COPY", "ADD"}
            else ()
        )
        yield Instruction(number, command, argument, lengths)


def _join_continuations(line: str, lines: Iterator[tuple[int, str]]):
    parts = []
    while match := _CONTINUATION.search(line):
        parts.append(line[: match.start()])
        line = next(
            (
                row
                for _, row in lines
                if row.strip() and not row.lstrip().startswith("#")
            ),
            "",
        )
    parts.append(line if parts else line.rstrip(" \t\v\f"))
    return "".join(parts)


def _heredoc_delimiters(arguments: str):
    for word in _SHELL_WORD.finditer(arguments):
        match = _HEREDOC.fullmatch(word[0])
        if match is None or not match[2]:
            continue
        strip_tabs, delimiter = match.groups()
        try:
            (end,) = shlex.split(delimiter)
        except ValueError:
            raise ValueError("dockerfile_heredoc_invalid") from None
        if end:
            yield strip_tabs, end


def _heredoc_lengths(lines: Iterator[tuple[int, str]], arguments: str):
    lengths = []
    for strip_tabs, end in _heredoc_delimiters(arguments):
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


def base_stage(source: str, target: str = "") -> Stage:
    """Follow a stage, or the last one, to the image that it starts from."""
    stages = from_stages(source)
    named = {stage.alias: stage for stage in stages if stage.alias}
    if target not in {"", *named}:
        raise ValueError(f"the Dockerfile has no stage {target}")
    stage = named[target] if target else stages[-1]
    while stage.image.lower() in named:
        stage = named[stage.image.lower()]
    return stage


def external_stages(source: str) -> tuple[Stage, ...]:
    """Require pinned external bases and declared stage references."""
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


_FLAG_QUOTED_OR_ESCAPED = r"""(?:\\.|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""
_RUN_FLAG = re.compile(
    rf"--(?:[^\s'\"\\]|{_FLAG_QUOTED_OR_ESCAPED})*(?=\s|$)", re.ASCII
)
_FLAG_PART = re.compile(_FLAG_QUOTED_OR_ESCAPED)


def _unquote_flag_part(match: re.Match[str]):
    part = match[0]
    if part.startswith("\\"):
        return part[1:]
    return re.sub(r"\\(.)", r"\1", part[1:-1])


def _run_flags(arguments: str):
    # Builder flags precede the command and use Dockerfile quoting.
    while arguments.startswith("--"):
        match = _RUN_FLAG.match(arguments)
        if match is None or not match[0].isascii():
            raise ValueError("dockerfile_run_flag_invalid")
        flag = _FLAG_PART.sub(_unquote_flag_part, match[0])
        if flag == "--":
            return
        yield flag
        arguments = arguments[match.end() :].lstrip(" \t\r\n\v\f")


def _run_mount_sources(arguments: str):
    for flag in _run_flags(arguments):
        if not flag.startswith("--mount="):
            continue
        options = flag.removeprefix("--mount=")
        try:
            fields = next(csv.reader([options], strict=True))
        except csv.Error:
            raise ValueError("dockerfile_run_mount_invalid") from None
        for field in fields:
            key, _, value = field.partition("=")
            if key.lower() == "from":
                yield value


def check_run_mount_sources(source: str) -> None:
    """Require RUN mount sources to name declared build stages."""
    stages = {stage.alias for stage in from_stages(source) if stage.alias}
    for row in instructions(source):
        if row.command == "RUN" and any(
            name.lower() not in stages
            for name in _run_mount_sources(row.arguments)
        ):
            raise ValueError("dockerfile_run_mount_stage_invalid")


_COPY_FLAG = re.compile(r"--([a-z-]+)=([^\s]+)\s+")
_LOCAL_PATH = re.compile(r"[.a-zA-Z0-9_/-]+")


def _copy_sources(arguments: str, stages: Set[str]):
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


def _declared(source: str, inputs: Collection[str]):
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


def check_copy_sources(source: str, inputs: Collection[str]) -> None:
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
