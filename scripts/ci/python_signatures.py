"""Run Ruff PLR0913 for new and expanded Python signatures."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from scripts.ci.python_functions import Definition, functions
from scripts.ci.python_size import (
    ROOTS,
    comparison_base,
    git,
    python_paths,
    working_source,
)

RULE = "PLR0913"
MAX_ARGS = 7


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
        *ROOTS,
    )
    fields = iter(os.fsdecode(diff).split("\0")[:-1])
    sources = {}
    for status in fields:
        before = next(fields)
        after = next(fields) if status.startswith("R") else before
        if after.endswith(".py"):
            sources[after] = before
    return sources


def argument_count(node: Definition) -> int:
    args = node.args
    return (
        len(args.posonlyargs)
        + len(args.args)
        + len(args.kwonlyargs)
        + int(args.vararg is not None)
        + int(args.kwarg is not None)
    )


def lint(repo: Path, paths: dict[str, str]) -> dict[str, list[dict]]:
    if not paths:
        return {}
    output = subprocess.check_output(
        [
            "ruff",
            "check",
            "--config",
            "ruff.toml",
            "--no-cache",
            "--select",
            RULE,
            "--config",
            f"lint.pylint.max-args = {MAX_ARGS}",
            "--force-exclude",
            "--exit-zero",
            "--output-format",
            "json",
            "--",
            *sorted(paths),
        ],
        cwd=repo,
    )
    findings: dict[str, list[dict]] = defaultdict(list)
    for row in json.loads(output):
        path = Path(row["filename"]).relative_to(repo).as_posix()
        if row["code"] != RULE:
            raise ValueError(
                f"{path!r}: fix {row['code']} before checking signatures"
            )
        findings[path].append(row)
    return findings


def check_file(repo: Path, path: str, old_source: str, findings: list[dict]):
    old_counts = {
        name: argument_count(node)
        for name, node in functions(old_source, path).items()
    }
    current = functions(working_source(repo, path), path)
    # The diagnostic points to the function name. Allow a line continuation
    # between the def keyword and the name.
    by_line = {
        line: (name, node)
        for name, node in current.items()
        for line in range(
            node.lineno, max(node.lineno + 1, node.body[0].lineno)
        )
    }
    for finding in findings:
        line = finding["location"]["row"]
        name, node = by_line[line]
        if name not in old_counts or argument_count(node) > old_counts[name]:
            yield (
                f"{path!r}:{line}: {RULE} {name}. {finding['message']}. "
                "Group related parameters or split the operation."
            )


def run(repo: Path, base: str) -> int:
    paths = changed_sources(repo, base)
    inherited = python_paths(repo, base)
    failures = []
    for path, findings in lint(repo, paths).items():
        before = paths[path]
        source = (
            git(repo, "show", f"{base}:{before}").decode()
            if before in inherited
            else ""
        )
        failures.extend(check_file(repo, path, source, findings))
    for failure in failures:
        print(failure, file=sys.stderr)
    return int(bool(failures))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=os.environ.get("BASE_SHA", ""))
    args = parser.parse_args()
    repo = Path.cwd()
    try:
        return run(repo, comparison_base(repo, args.base))
    except (
        OSError,
        ValueError,
        SyntaxError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        print(
            f"{exc}. Check the source and comparison commit.", file=sys.stderr
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
