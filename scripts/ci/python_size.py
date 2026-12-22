"""Check Python size ceilings against source-bound, shrink-only baselines."""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from scripts.ci.duplication import renamed_paths
from scripts.ci.python_functions import functions

ROOTS = ("search", "scripts", "tests", "deploy")
ISSUE = 913


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=repo)


def python_paths(repo: Path, base: str | None = None) -> set[str]:
    if base is None:
        paths = git(repo, "ls-files", "-z", "--", *ROOTS)
    else:
        paths = git(repo, "ls-tree", "-rz", "--name-only", base, "--", *ROOTS)
    return {
        os.fsdecode(path)
        for path in paths.split(b"\0")
        if path.endswith(b".py")
    }


def comparison_base(repo: Path, ref: str) -> str:
    if ref:
        return (
            git(
                repo,
                "rev-parse",
                "--verify",
                "--end-of-options",
                f"{ref}^{{commit}}",
            )
            .decode()
            .strip()
        )
    return git(repo, "merge-base", "origin/main", "HEAD").decode().strip()


def cognitive_scores(path: str, source: str) -> dict[str, int]:
    from complexipy import code_complexity

    measured = code_complexity(source, no_ignore=True, with_plans=False)
    native = {
        (row.name, row.line_end): row.complexity for row in measured.functions
    }
    scores = {}
    for name, node in functions(source, path).items():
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


@dataclass(frozen=True)
class Gate:
    limit: int
    measure: Callable[[str, str], dict[str, int]]
    advice: str
    excludes: tuple[str, ...] = ()

    def applies(self, path: str) -> bool:
        return not path.startswith(self.excludes)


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
}


def baseline_path(name: str) -> str:
    return f"scripts/ci/{name}-baseline.json"


def read_baseline(data: bytes, gate: Gate) -> dict[str, dict[str, int]]:
    baseline = json.loads(data)
    if (
        baseline["kind"] != "debt baseline"
        or baseline["tracking_issue"] != ISSUE
    ):
        raise ValueError("Keep the Python size baseline linked to Issue #913.")
    entries = baseline["entries"]
    for path, scores in entries.items():
        if (
            not path.endswith(".py")
            or not scores
            or not all(
                name and type(value) is int and value > gate.limit
                for name, value in scores.items()
            )
        ):
            raise ValueError("List only Python definitions above the limit.")
    return entries


def working_source(repo: Path, path: str) -> str:
    file = repo / path
    if file.resolve() != file:
        raise ValueError(f"{path!r}: use a regular Python source file.")
    return file.read_text(encoding="utf-8")


def inventory(repo: Path, gate: Gate) -> dict[str, dict[str, int]]:
    paths = {path for path in python_paths(repo) if (repo / path).is_file()}
    missing = [
        root
        for root in ROOTS
        if not any(path.startswith(root + "/") for path in paths)
    ]
    if missing:
        raise ValueError(f"No tracked Python source in: {', '.join(missing)}")

    selected = {path for path in paths if gate.applies(path)}
    if not selected:
        raise ValueError("No tracked Python source selected by this size gate")
    entries = {}
    for path in sorted(selected):
        scores = gate.measure(path, working_source(repo, path))
        over = {
            name: score for name, score in scores.items() if score > gate.limit
        }
        if over:
            entries[path] = over
    return entries


def violations(repo: Path, base: str, name: str, gate: Gate) -> Iterator[str]:
    location = baseline_path(name)
    listed = read_baseline((repo / location).read_bytes(), gate)
    inherited = None
    if git(repo, "ls-tree", base, "--", location):
        inherited = read_baseline(
            git(repo, "show", f"{base}:{location}"), gate
        )
    old_paths = python_paths(repo, base)
    old_names = {new: old for old, new in renamed_paths(repo, base).items()}
    current = inventory(repo, gate)
    for path in sorted(current.keys() | listed.keys()):
        old = {}
        old_name = old_names.get(path, path)
        if old_name in old_paths and current.get(path):
            old = gate.measure(
                path, git(repo, "show", f"{base}:{old_name}").decode()
            )
        ceilings = old if inherited is None else inherited.get(old_name, {})
        yield from file_violations(
            path,
            gate,
            current.get(path, {}),
            listed.get(path, {}),
            old,
            ceilings,
        )


def file_violations(
    path, gate, scores, listed, old, ceilings
) -> Iterator[str]:
    for label in sorted(scores.keys() | listed.keys()):
        score = scores.get(label)
        ceiling = ceilings.get(label, gate.limit)
        prefix = f"{path!r} {label}:"
        if score is not None and score > ceiling:
            previous = old.get(label, "new")
            yield (
                f"{prefix} {previous} -> {score} (limit {ceiling}). "
                f"{gate.advice}"
            )
        elif score != listed.get(label):
            detail = (
                f"set its recorded value to {score}"
                if score
                else "remove its entry"
            )
            yield f"{prefix} {detail} in the shrink-only baseline."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gate", choices=GATES)
    parser.add_argument("--base", default=os.environ.get("BASE_SHA", ""))
    args = parser.parse_args()
    repo = Path.cwd()
    try:
        base = comparison_base(repo, args.base)
        failures = list(violations(repo, base, args.gate, GATES[args.gate]))
    except (
        OSError,
        ValueError,
        SyntaxError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        print(
            f"{exc}. Check the source, baseline and comparison commit.",
            file=sys.stderr,
        )
        return 2
    for failure in failures:
        print(f"{args.gate}: {failure}", file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
