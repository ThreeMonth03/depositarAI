"""Ratchet embedded programs and statically check the retained snippets."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import shlex
import subprocess
import sys
import tempfile
import warnings
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from textwrap import dedent
from typing import Iterator

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from scripts.ci.duplication import renamed_paths

BASELINE = Path("scripts/ci/programs-in-strings.json")
ISSUE = 913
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
ACTION_EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)


@dataclass(frozen=True, order=True)
class Key:
    path: str
    kind: str
    sha256: str


# #975 PR-3 removes this previously unscanned checkout program.
CHECKOUT_PROGRAM = Key(
    ".github/actions/checkout-tests/action.yml",
    "workflow-run",
    "0d77f85ef55a13dfb996bc7d6078169072b6ac743b3413caf593b98ea723f8c8",
)


class GitHubRunError(ValueError):
    """A run key has no supported GitHub Actions context."""


@dataclass(frozen=True)
class Snippet:
    path: str
    line: int
    kind: str
    language: str
    code: str
    parameters: str = ""

    @property
    def key(self) -> Key:
        contents = "\0".join((self.language, self.parameters, self.code))
        digest = hashlib.sha256(contents.encode("utf-8")).hexdigest()
        return Key(self.path, self.kind, digest)

    @property
    def location(self) -> str:
        return f"{self.path!r}:{self.line} ({self.kind})"


@dataclass(frozen=True)
class Entry:
    count: int
    findings: frozenset[str]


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


def literal(node: ast.AST) -> tuple[str, str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, ""
    if isinstance(node, ast.JoinedStr):
        parameters = [
            ast.dump(value)
            for value in node.values
            if isinstance(value, ast.FormattedValue)
        ]
        return (
            "".join(
                value.value
                if isinstance(value, ast.Constant)
                and isinstance(value.value, str)
                else PLACEHOLDER
                for value in node.values
            ),
            "\n".join(parameters),
        )
    return "", ""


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
        raw, parameters = literal(node)
        code = dedent(raw).strip("\n")
        if program_length(code) <= PROGRAM_LINES:
            continue
        if python_program(code):
            yield Snippet(
                path, node.lineno, "python-string", "python", code, parameters
            )
        elif SHELL_MARKERS.search(code):
            yield Snippet(
                path, node.lineno, "shell-string", "bash", code, parameters
            )


def heredoc_end(lines: list[str], start: int, word: str, tabs: bool) -> int:
    for index in range(start, len(lines)):
        line = lines[index]
        if (line.lstrip("\t") if tabs else line) == word:
            return index
    return -1


def heredoc_language(command: str, word: str, code: str) -> str:
    if re.search(r"\bpython(?:3(?:\.\d+)?)?\b", command) or word == "PY":
        return "python"
    if re.search(r"\b(?:ba)?sh\b", command) or SHELL_MARKERS.search(code):
        return "bash"
    return "data"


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
                language = heredoc_language(line[: match.start()], word, code)
                yield Snippet(path, start + 1, "heredoc", language, code)
            start = end + 1


def mapping(node: Node | None) -> dict[str, Node]:
    if isinstance(node, MappingNode):
        return {
            key.value: value
            for key, value in node.value
            if isinstance(key, ScalarNode)
        }
    return {}


def default_shell(fields: dict[str, Node]) -> Node | None:
    return mapping(mapping(fields.get("defaults")).get("run")).get("shell")


def yaml_fields(
    node: Node | None,
    position: tuple[str | int, ...] = (),
    ancestors: frozenset[Node] = frozenset(),
) -> Iterator[tuple[tuple[str | int, ...], ScalarNode, Node, MappingNode]]:
    # Count reused aliases at each position while avoiding recursive aliases.
    if node in ancestors:
        return
    if isinstance(node, MappingNode):
        ancestors |= {node}
        for key, value in node.value:
            if isinstance(key, ScalarNode):
                yield position, key, value, node
                yield from yaml_fields(
                    value, (*position, key.value), ancestors
                )
            else:
                yield from yaml_fields(key, position, ancestors)
                yield from yaml_fields(value, position, ancestors)
    elif isinstance(node, SequenceNode):
        for index, value in enumerate(node.value):
            yield from yaml_fields(
                value, (*position, index), ancestors | {node}
            )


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


def workflow_shell(root: Node, position: tuple[str | int, ...]) -> Node | None:
    workflow = mapping(root)
    if len(position) >= 2 and position[0] == "jobs":
        job = mapping(mapping(workflow.get("jobs")).get(str(position[1])))
        return default_shell(job) or default_shell(workflow)
    return default_shell(workflow)


def github_runs(
    path: str, root: Node, limit: int | None
) -> Iterator[tuple[ScalarNode, str]]:
    for position, key, value, parent in yaml_fields(root):
        if key.value != "run":
            continue
        if limit is None:
            raise GitHubRunError(
                f"{path!r}:{key.start_mark.line + 1}: "
                "run key in unrecognised GitHub YAML."
            )
        # A mapping under defaults.run holds settings, not a command.
        if not isinstance(value, ScalarNode):
            continue
        shell = mapping(parent).get("shell")
        if shell is None and limit == WORKFLOW_LINES:
            shell = workflow_shell(root, position)
        name = (
            shell.value.split(maxsplit=1)
            if isinstance(shell, ScalarNode)
            else []
        )
        yield value, name[0] if name else "bash"


def github_blocks(path: str, source: str) -> Iterator[Snippet]:
    lines = source.splitlines()
    for root in yaml.compose_all(source, Loader=yaml.SafeLoader):
        limit = github_run_limit(path, root)
        for node, shell in github_runs(path, root, limit):
            first = node.start_mark.line
            last = node.end_mark.line
            if node.style in {"|", ">"}:
                body = "\n".join(lines[first + 1 : last]).strip("\n")
                length = len(body.splitlines())
            else:
                length = max(last - first + 1, len(node.value.splitlines()))
            if limit is not None and length > limit:
                yield Snippet(
                    path, first + 1, "workflow-run", shell, node.value
                )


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


def read_baseline(data: bytes) -> dict[Key, Entry]:
    book = json.loads(data)
    if book["kind"] != "debt baseline" or book["tracking_issue"] != ISSUE:
        raise ValueError("Keep the debt baseline linked to Issue #913.")
    entries = {}
    for row in book["entries"]:
        key = Key(row["path"], row["kind"], row["sha256"])
        findings = row.get("findings", [])
        if (
            key in entries
            or not re.fullmatch(r"[0-9a-f]{64}", key.sha256)
            or type(row["count"]) is not int
            or row["count"] < 1
            or not row["reason"].strip()
            or len(set(findings)) != len(findings)
        ):
            raise ValueError("Use unique, counted fingerprints with reasons.")
        entries[key] = Entry(row["count"], frozenset(findings))
    return entries


def inherited(
    repo: Path, ref: str, listed: dict[Key, Entry]
) -> dict[Key, Entry]:
    base = git(repo, "merge-base", "--", ref, "HEAD").decode().strip()
    if git(repo, "ls-tree", base, "--", BASELINE.as_posix()):
        entries = read_baseline(git(repo, "show", f"{base}:{BASELINE}"))
        adopt_checkout_program(repo, base, listed, entries)
        moved = renamed_paths(repo, base)
        return {
            replace(key, path=moved.get(key.path, key.path)): entry
            for key, entry in entries.items()
        }
    # The initial baseline can only adopt snippets present in the base tree.
    counts: Counter[Key] = Counter()
    for path in sorted({key.path for key in listed}):
        scan = detector(path)
        if scan and git(repo, "ls-tree", base, "--", path):
            source = git(repo, "show", f"{base}:{path}").decode()
            counts.update(snippet.key for snippet in scan(path, source))
    return {
        key: Entry(count, listed[key].findings)
        for key, count in counts.items()
        if key in listed
    }


def adopt_checkout_program(
    repo: Path, base: str, listed: dict[Key, Entry], entries: dict[Key, Entry]
) -> None:
    # Admit only the reviewed fingerprint, and only while the base has it.
    key = CHECKOUT_PROGRAM
    if key in entries or key not in listed:
        return
    if git(repo, "ls-tree", base, "--", key.path):
        source = git(repo, "show", f"{base}:{key.path}").decode()
        if any(s.key == key for s in github_blocks(key.path, source)):
            entries[key] = Entry(1, frozenset())


def lint_command(group: str) -> list[str]:
    if group != "shell":
        return [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            f"--target-version={group}",
            "--no-cache",
            "--select",
            "E4,E7,E9,F,B",
            "--output-format",
            "json",
            "--config",
            f'builtins = ["{PLACEHOLDER}"]',
        ]
    return [
        str(Path(sys.executable).with_name("shellcheck")),
        "--norc",
        "--format=json",
    ]


def write_snippet(directory: Path, index: int, snippet: Snippet) -> Path:
    code = snippet.code
    if snippet.kind == "workflow-run":
        code = ACTION_EXPRESSION.sub(PLACEHOLDER, code)
    if snippet.language.startswith("python"):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            compile(code, snippet.location, "exec", dont_inherit=True)
        file = directory / f"{index}.py"
    else:
        if not code.startswith("#!"):
            code = f"#!/bin/{snippet.language}\n" + code
        file = directory / f"{index}.sh"
    file.write_text(code + "\n", encoding="utf-8")
    return file


def snippet_lint_group(file: Path) -> str:
    if file.suffix == ".sh":
        return "shell"
    # Preserve the host lint floor for portable snippets. Use the product
    # target when the snippet itself requires newer Python syntax.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        try:
            ast.parse(file.read_text(encoding="utf-8"), feature_version=(3, 9))
        except SyntaxError:
            return "py312"
    return "py39"


def lint_snippets(snippets: list[Snippet]) -> dict[Key, set[str]]:
    diagnostics: dict[Key, set[str]] = {}
    with tempfile.TemporaryDirectory(prefix="embedded-programs-") as scratch:
        directory = Path(scratch)
        groups: dict[str, list[str]] = {}
        for index, snippet in enumerate(snippets):
            if snippet.language not in {"python", "python3", "bash", "sh"}:
                continue
            file = write_snippet(directory, index, snippet)
            groups.setdefault(snippet_lint_group(file), []).append(str(file))
        for group, files in groups.items():
            collect_findings(group, files, snippets, diagnostics)
    return diagnostics


def collect_findings(group, files, snippets, diagnostics):
    run = subprocess.run(
        [*lint_command(group), *files],
        capture_output=True,
        check=False,
        timeout=60,
    )
    if run.returncode not in {0, 1}:
        raise ValueError(f"Could not run the locked {group} linter.")
    for finding in json.loads(run.stdout):
        if group != "shell":
            file = finding["filename"]
            line = finding["location"]["row"]
            column = finding["location"]["column"]
            code = finding["code"]
        else:
            file = finding["file"]
            line = finding["line"]
            column = finding["column"]
            code = f"SC{finding['code']}"
        key = snippets[int(Path(file).stem)].key
        diagnostics.setdefault(key, set()).add(f"{code}@{line}:{column}")


def ratchet(
    snippets: list[Snippet], listed: dict[Key, Entry], base: dict[Key, Entry]
) -> list[str]:
    messages = []
    counts: Counter[Key] = Counter()
    for snippet in snippets:
        key = snippet.key
        counts[key] += 1
        allowed = min(
            entries.get(key, Entry(0, frozenset())).count
            for entries in (listed, base)
        )
        if counts[key] > allowed:
            messages.append(f"{snippet.location}: extract to a real file.")
    for key, entry in sorted(listed.items()):
        if counts[key] < entry.count:
            messages.append(f"{key.path!r}: prune stale entry {key.sha256}.")
        previous = base.get(key)
        if previous is None or not entry.findings <= previous.findings:
            messages.append(f"{key.path!r}: the baseline is shrink-only.")
    return messages


def lint_ratchet(snippets, listed):
    messages = []
    findings = lint_snippets(snippets)
    for key, entry in sorted(listed.items()):
        current = findings.get(key, set())
        for code in sorted(current - entry.findings):
            messages.append(
                f"{key.path!r}: fix {code} in embedded program {key.sha256}."
            )
        for code in sorted(entry.findings - current):
            messages.append(
                f"{key.path!r}: prune stale finding {code} for {key.sha256}."
            )
    return messages


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args()
    repo = Path.cwd()
    try:
        listed = read_baseline((repo / BASELINE).read_bytes())
        base = inherited(repo, args.base, listed)
        snippets = list(inventory(repo))
        messages = ratchet(snippets, listed, base)
        if not messages:
            messages = lint_ratchet(snippets, listed)
    except GitHubRunError as error:
        print(str(error), file=sys.stderr)
        return 1
    except SyntaxError as error:
        print(
            f"{error.filename}: fix Python syntax before running the ratchet.",
            file=sys.stderr,
        )
        return 2
    except (
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ):
        print(
            "Cannot check embedded programs. The lint tools or the base "
            "commit are missing. Commit your work and run "
            "make ci-dev LANES=embedded-programs, which has both.",
            file=sys.stderr,
        )
        return 2
    for message in messages:
        print(message, file=sys.stderr)
    if messages:
        return 1
    counts = Counter(snippet.kind for snippet in snippets)
    print("Embedded programs checked:", dict(sorted(counts.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
