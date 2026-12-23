"""Reject programs embedded in strings, heredocs and workflow steps."""

from __future__ import annotations

import ast
import re
import shlex
import subprocess
import sys
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from textwrap import dedent

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

PROGRAM_LINES = 5
WORKFLOW_LINES = 15
PLACEHOLDER = "__embedded_value__"
SHELL_MARKERS = re.compile(
    r"(?m)^[ \t]*(?:#![^\n]*\b(?:ba|da|k|z)?sh\b|"
    r"set[ \t]+-[a-zA-Z]|(?:if|for|while)\b[^\n]*;[ \t]*(?:then|do)\b|"
    r"(?:echo|printf|exec|source|trap|cd|mkdir|chmod|rm)[ \t]+|"
    r"export[ \t]+\w+(?:=|[ \t]*$)|\[\[)|\$[({]"
)
HEREDOC = re.compile(
    r"(?<!<)<<(?P<tabs>-)?[ \t]*"
    r"""(?P<word>'[^']+'|"[^"]+"|\\?[\w.-]+)(?=[ \t;|&<>()]|$)"""
    r"""|(?<![^\s;|&()])\#.*|\\.|\(\([^)]*\)\)|'[^']*'"""
    r'|"(?:[^"\\$]|\\.|\$(?!\())*"'
)


class GitHubRunError(ValueError):
    """A run key has no supported GitHub Actions context."""


@dataclass(frozen=True)
class Snippet:
    path: str
    line: int
    kind: str

    @property
    def location(self) -> str:
        return f"{self.path!r}:{self.line} ({self.kind})"


def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True
    ).stdout


def program_length(source: str) -> int:
    return sum(bool(line.strip()) for line in source.splitlines())


def python_program(source: str) -> bool:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        try:
            tree = ast.parse(source)
            compile(tree, "<embedded Python>", "exec", dont_inherit=True)
        except (SyntaxError, ValueError):
            return False
    # Dictionaries, bare names and comment blocks can be valid Python data.
    return any(
        not isinstance(statement, ast.Expr)
        or any(isinstance(node, ast.Call) for node in ast.walk(statement))
        for statement in tree.body
    )


def literal(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            value.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str)
            else PLACEHOLDER
            for value in node.values
        )
    return ""


def python_strings(path: str, source: str) -> Iterator[Snippet]:
    tree = ast.parse(source, filename=path)
    pieces = {
        id(piece)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for piece in node.values
    }
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, owners)
        and ast.get_docstring(node, clean=False) is not None
        and isinstance(node.body[0], ast.Expr)
    }
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Constant, ast.JoinedStr)):
            continue
        if id(node) in pieces or id(node) in docstrings:
            continue
        code = dedent(literal(node)).strip("\n")
        if program_length(code) <= PROGRAM_LINES:
            continue
        if python_program(code):
            yield Snippet(path, node.lineno, "python-string")
        elif SHELL_MARKERS.search(code):
            yield Snippet(path, node.lineno, "shell-string")


def heredoc_end(lines: list[str], start: int, word: str, tabs: bool) -> int:
    for index in range(start, len(lines)):
        line = lines[index]
        if (line.lstrip("\t") if tabs else line) == word:
            return index
    return -1


def shell_heredocs(path: str, source: str) -> Iterator[Snippet]:
    lines = source.splitlines()
    start = 0
    for index, line in enumerate(lines):
        if index < start:
            continue
        start = index + 1
        while start < len(lines) and lines[start - 1].endswith("\\"):
            line = line[:-1] + lines[start]
            start += 1
        for match in HEREDOC.finditer(line):
            if not match["word"]:
                continue
            word = shlex.split(match["word"])[0]
            tabs = bool(match["tabs"])
            end = heredoc_end(lines, start, word, tabs)
            if end < 0:
                continue
            body = lines[start:end]
            code = "\n".join(row.lstrip("\t") if tabs else row for row in body)
            if program_length(code) > PROGRAM_LINES:
                yield Snippet(path, start + 1, "heredoc")
            start = end + 1


def mapping(node: Node | None) -> dict[str, Node]:
    if isinstance(node, MappingNode):
        return {
            key.value: value
            for key, value in node.value
            if isinstance(key, ScalarNode)
        }
    return {}


def yaml_fields(
    node: Node | None, ancestors: frozenset[Node] = frozenset()
) -> Iterator[tuple[ScalarNode, Node]]:
    # Count each use of an alias, but do not follow recursive aliases.
    if node in ancestors:
        return
    if isinstance(node, MappingNode):
        ancestors |= {node}
        for key, value in node.value:
            if isinstance(key, ScalarNode):
                yield key, value
            else:
                yield from yaml_fields(key, ancestors)
            yield from yaml_fields(value, ancestors)
    elif isinstance(node, SequenceNode):
        for value in node.value:
            yield from yaml_fields(value, ancestors | {node})


def github_run_limit(path: str, root: Node) -> int | None:
    file = Path(path)
    if file.parent == Path(".github/workflows") and isinstance(
        mapping(root).get("jobs"), MappingNode
    ):
        return WORKFLOW_LINES
    if file.is_relative_to(".github/actions") and file.name in {
        "action.yaml",
        "action.yml",
    }:
        using = mapping(mapping(root).get("runs")).get("using")
        if isinstance(using, ScalarNode) and using.value == "composite":
            return PROGRAM_LINES
    return None


def github_runs(
    path: str, root: Node, limit: int | None
) -> Iterator[ScalarNode]:
    for key, value in yaml_fields(root):
        if key.value != "run":
            continue
        if limit is None:
            raise GitHubRunError(
                f"{path!r}:{key.start_mark.line + 1}: "
                "run key in unrecognised GitHub YAML."
            )
        # A mapping under defaults.run holds settings, not a command.
        if isinstance(value, ScalarNode):
            yield value


def github_blocks(path: str, source: str) -> Iterator[Snippet]:
    lines = source.splitlines()
    for root in yaml.compose_all(source, Loader=yaml.SafeLoader):
        limit = github_run_limit(path, root)
        for node in github_runs(path, root, limit):
            first = node.start_mark.line
            last = node.end_mark.line
            if node.style in {"|", ">"}:
                body = "\n".join(lines[first + 1 : last]).strip("\n")
                length = len(body.splitlines())
            else:
                length = max(last - first + 1, len(node.value.splitlines()))
            if limit is not None and length > limit:
                yield Snippet(path, first + 1, "workflow-run")


def is_github_yaml(path: str) -> bool:
    return path.startswith(".github/") and Path(path).suffix.lower() in {
        ".yaml",
        ".yml",
    }


def detector(path: str):
    suffix = Path(path).suffix
    if suffix == ".py":
        return python_strings
    if suffix in {".sh", ".bash"}:
        return shell_heredocs
    if is_github_yaml(path):
        return github_blocks
    return None


def inventory(repo: Path) -> Iterator[Snippet]:
    for path in sorted(
        set(
            git(
                repo,
                "ls-files",
                "-z",
                "--",
                "*.py",
                "*.sh",
                "*.bash",
                ".github",
            )
            .decode()
            .split("\0")
        )
    ):
        scan = detector(path)
        file = repo / path
        if is_github_yaml(path) and file.is_symlink():
            raise GitHubRunError(f"{path!r}: expected a GitHub YAML file.")
        if scan is not None and file.is_file() and not file.is_symlink():
            yield from scan(path, file.read_text(encoding="utf-8"))


def main() -> int:
    try:
        snippets = list(inventory(Path.cwd()))
    except GitHubRunError as error:
        print(str(error), file=sys.stderr)
        return 1
    except SyntaxError as error:
        print(
            f"{error.filename}: fix Python syntax before running the check.",
            file=sys.stderr,
        )
        return 2
    except (OSError, ValueError, subprocess.SubprocessError, yaml.YAMLError):
        print(
            "Cannot check embedded programs. The lint tools are missing. "
            "Commit your work and run "
            "make ci-dev LANES=embedded-programs, which has them.",
            file=sys.stderr,
        )
        return 2
    for snippet in snippets:
        print(f"{snippet.location}: extract to a real file.", file=sys.stderr)
    return int(bool(snippets))


if __name__ == "__main__":
    sys.exit(main())
