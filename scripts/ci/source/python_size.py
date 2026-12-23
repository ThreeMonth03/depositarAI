"""Keep changed Python within its size limits, compared with the merge base.

A definition over the limit may not grow, and a new one may not exceed the
limit. Definitions above the limit on the merge base are allowed as they are,
so a checkout without changes since that commit has nothing to decide.
"""

from __future__ import annotations

import argparse
import ast
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOTS = ("src", "scripts", "tests", "deploy")
# Before the rename, the package was in search/.
# Delete this in the first pull request after the rename.
BASE_ROOTS = (*ROOTS, "search")
Definition = ast.FunctionDef | ast.AsyncFunctionDef


class Definitions(ast.NodeVisitor):
    """Name each function by its place, independently of line wrapping."""

    def __init__(self, path: str, source: str) -> None:
        self.nodes: dict[str, Definition] = {}
        self.methods: set[str] = set()
        self.parents: list[tuple[str, ast.AST]] = []
        self.occurrences: Counter[str] = Counter()
        self.visit(ast.parse(source, filename=path))

    def visit_scope(self, node: Definition | ast.ClassDef) -> None:
        parents = [name for name, _ in self.parents]
        name = "::".join([*parents, node.name])
        self.occurrences[name] += 1
        occurrence = self.occurrences[name]
        unique = f"{node.name}#{occurrence}" if occurrence > 1 else node.name
        name = "::".join([*parents, unique])
        if not isinstance(node, ast.ClassDef):
            self.nodes[name] = node
            if self.parents and isinstance(self.parents[-1][1], ast.ClassDef):
                self.methods.add(name)
        self.parents.append((unique, node))
        self.generic_visit(node)
        self.parents.pop()

    visit_FunctionDef = visit_scope
    visit_AsyncFunctionDef = visit_scope
    visit_ClassDef = visit_scope


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=repo)


def python_paths(repo: Path, base: str | None = None) -> set[str]:
    if base is None:
        paths = git(repo, "ls-files", "-z", "--", *ROOTS)
    else:
        paths = git(
            repo, "ls-tree", "-rz", "--name-only", base, "--", *BASE_ROOTS
        )
    return {
        os.fsdecode(path)
        for path in paths.split(b"\0")
        if path.endswith(b".py")
    }


def comparison_base(repo: Path, ref: str) -> str:
    """Find where HEAD left the base, and fail when they share no history."""
    ref = ref or "refs/remotes/origin/main"
    base = git(repo, "merge-base", "--", ref, "HEAD")
    return base.decode().strip()


def changed_sources(repo: Path, base: str) -> dict[str, str]:
    """Map changed Python paths to their base paths, following Git renames."""
    diff = git(
        repo,
        "diff",
        "--no-ext-diff",
        "--name-status",
        "--find-renames",
        "--diff-filter=AMRT",
        "-z",
        base,
        "--",
        *BASE_ROOTS,
    )
    fields = iter(os.fsdecode(diff).split("\0")[:-1])
    sources = {}
    for status in fields:
        before = next(fields)
        after = next(fields) if status.startswith("R") else before
        if after.endswith(".py"):
            sources[after] = before
    return sources


def cognitive_scores(path: str, source: str) -> dict[str, int]:
    from complexipy import code_complexity

    measured = code_complexity(source, no_ignore=True, with_plans=False)
    native = {
        (row.name, row.line_end): row.complexity for row in measured.functions
    }
    scores = {}
    for name, node in Definitions(path, source).nodes.items():
        tool_name = "::".join(part.split("#")[0] for part in name.split("::"))
        score = native.get((tool_name, node.end_lineno or node.lineno))
        # Complexipy folds local functions into their enclosing function.
        # Score each local definition on its own as well.
        if score is None:
            local = code_complexity(
                ast.unparse(node), no_ignore=True, with_plans=False
            )
            score = local.functions[0].complexity
        scores[name] = score
    return scores


def module_lines(_path: str, source: str) -> dict[str, int]:
    lines = source.count("\n") + int(
        bool(source) and not source.endswith("\n")
    )
    return {"<module>": lines}


def argument_counts(path: str, source: str) -> dict[str, int]:
    """Count the parameters that a caller supplies, like Ruff PLR0913."""
    definitions = Definitions(path, source)
    counts = {}
    for name, node in definitions.nodes.items():
        decorators = {
            ast.unparse(decorator).rpartition(".")[2]
            for decorator in node.decorator_list
        }
        args = node.args
        named = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        count = sum(not arg.arg.startswith("_") for arg in named)
        # Python supplies self or cls.
        if name in definitions.methods and "staticmethod" not in decorators:
            count -= 1
        if count > MAX_ARGUMENTS:
            # A signature over the limit cannot grow by *args or **kwargs.
            count += (args.vararg is not None) + (args.kwarg is not None)
        # Another signature decides the parameters of these two.
        counts[name] = 0 if decorators & {"overload", "override"} else count
    return counts


@dataclass(frozen=True)
class Gate:
    limit: int
    measure: Callable[[str, str], dict[str, int]]
    advice: str
    excludes: tuple[str, ...] = ()

    def applies(self, path: str) -> bool:
        return not path.startswith(self.excludes)


MAX_ARGUMENTS = 7
GATES = {
    "cognitive-complexity": Gate(
        15,
        cognitive_scores,
        "Extract an independent decision into a helper or use guard clauses "
        "to reduce nesting.",
    ),
    "module-length": Gate(
        1000,
        module_lines,
        "Move an independent responsibility into a separate module.",
        excludes=("tests/",),
    ),
    "argument-count": Gate(
        MAX_ARGUMENTS,
        argument_counts,
        "Group related parameters or split the operation.",
    ),
}


def working_source(repo: Path, path: str) -> str:
    file = repo / path
    if file.resolve() != file:
        raise ValueError(f"{path!r}: use a regular Python source file.")
    return file.read_text(encoding="utf-8")


def check_scope(repo: Path) -> None:
    """Fail when a source root moved and the gate would check nothing."""
    paths = python_paths(repo)
    missing = [
        root
        for root in ROOTS
        if not any(path.startswith(root + "/") for path in paths)
    ]
    if missing:
        raise ValueError(f"No tracked Python source in: {', '.join(missing)}")


def violations(
    repo: Path, base: str, gate: Gate, changed: dict[str, str]
) -> Iterator[str]:
    inherited = {
        path for path in python_paths(repo, base) if gate.applies(path)
    }
    for path, before in sorted(changed.items()):
        scores = gate.measure(path, working_source(repo, path))
        if max(scores.values(), default=0) <= gate.limit:
            continue
        # A path that the gate skipped on the base has no allowance to keep.
        old = (
            gate.measure(path, git(repo, "show", f"{base}:{before}").decode())
            if before in inherited
            else {}
        )
        for label, score in sorted(scores.items()):
            # Longer import names add a few lines to a module that moves.
            # Delete this in the first pull request after the rename.
            growth = (label == "<module>") * (before != path) * 8
            ceiling = max(gate.limit, old.get(label, 0) + growth)
            if score > ceiling:
                yield (
                    f"{path!r} {label}: {old.get(label, 'new')} -> {score} "
                    f"(limit {ceiling}). {gate.advice}"
                )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gate", choices=GATES)
    parser.add_argument("--base", default=os.environ.get("BASE_SHA", ""))
    args = parser.parse_args()
    repo, gate = Path.cwd(), GATES[args.gate]
    try:
        check_scope(repo)
        base = comparison_base(repo, args.base)
        changed = {
            path: before
            for path, before in changed_sources(repo, base).items()
            if gate.applies(path)
        }
        failures = list(violations(repo, base, gate, changed))
    except (
        OSError,
        ValueError,
        SyntaxError,
        subprocess.SubprocessError,
    ) as exc:
        print(
            f"{exc}. Check the source and comparison commit.",
            file=sys.stderr,
        )
        return 2
    for failure in failures:
        print(f"{args.gate}: {failure}", file=sys.stderr)
    print(f"{args.gate}: {len(changed)} changed files since {base[:12]}")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
