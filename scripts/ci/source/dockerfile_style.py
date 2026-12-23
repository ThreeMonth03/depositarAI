"""Lint the repository's Dockerfiles."""

import json
import os
import re
import sys
from pathlib import Path
from subprocess import PIPE, run

from depositarai.operations import dockerfile
from depositarai.operations.shared.paths import repository_root
from scripts.ci.source.install_policy import git

ROOT = repository_root()
CONFIG = ".hadolint.yaml"
DOCKER_ROOT = Path("deploy/docker")
FRONTEND = "# syntax=docker/dockerfile:"
SYNTAX = re.compile(rf"{FRONTEND}1\.\d+\.\d+@sha256:[0-9a-f]{{64}}")
BASE_LINE = re.compile(
    rf"FROM ({dockerfile.PIN.pattern}) AS [a-z0-9][a-z0-9.-]*-base"
)
PIN_LITERAL = re.compile(
    dockerfile.PIN.pattern.replace("@sha256:", r"""@sha256:(?:["']\s+["'])?""")
)
FINAL_USER = re.compile(r"[1-9][0-9]*(?::[0-9]+)?")


def dockerfiles(repo):
    paths = {
        Path(path) for path in git(repo, "ls-files", "-z").split("\0") if path
    }
    return sorted(path for path in paths if is_dockerfile(path))


def is_dockerfile(path):
    name = path.name.lower()
    return not name.endswith(".dockerignore") and (
        name == "dockerfile"
        or path.name.startswith("Dockerfile.")
        or "dockerfile" in name.split(".")[1:]
    )


def coverage_errors(repo, paths):
    for path in paths:
        file = repo / path
        if DOCKER_ROOT not in path.parents:
            yield f"{path}: move the Dockerfile under {DOCKER_ROOT}"
        elif file.resolve() != file or not file.is_file():
            yield f"{path}: expected a regular, tracked Dockerfile"


def final_user(source, rows):
    stages = {stage.line: stage for stage in dockerfile.from_stages(source)}
    user = ""
    users = {}
    alias = ""
    for row in rows:
        if row.command == "FROM":
            if alias:
                users[alias] = user
            image, alias, _ = stages[row.number]
            user = users.get(image.lower(), "")
        elif row.command == "USER":
            user = row.arguments
    return user


def _run_mount_findings(source):
    try:
        dockerfile.check_run_mount_sources(source)
    except ValueError as exc:
        yield (
            "run-mount-source",
            f"Use valid RUN flags and declared mount stages ({exc})",
        )


def template_findings(source):
    lines = source.splitlines()
    syntax, check = (lines + ["", ""])[:2]
    if not SYNTAX.fullmatch(syntax) or check != "# check=error=true":
        yield "frontend", "Pin syntax and set error=true"
    rows = tuple(dockerfile.instructions(source))
    for row in rows:
        if row.command == "RUN" and any(size > 5 for size in row.heredocs):
            message = f"Move RUN heredoc at line {row.number} into a file"
            yield "run-heredoc", message
    other_lines = "\n".join(
        line
        for line in lines
        if not SYNTAX.fullmatch(line) and not BASE_LINE.fullmatch(line)
    )
    for pin in PIN_LITERAL.finditer(other_lines):
        yield "base-outside-from", f"Pin the base in literal FROM: {pin[0]}"
    try:
        dockerfile.external_stages(source)
    except ValueError as exc:
        yield "base-stage", f"Use valid digest-pinned stages ({exc})"
    yield from _run_mount_findings(source)
    user = final_user(source, rows)
    if not FINAL_USER.fullmatch(user):
        yield "final-user", "Set a numeric non-root final USER"


def lint_findings(repo, source):
    result = run(
        ["hadolint", "--config", CONFIG, "--format", "json", "--no-fail", "-"],
        cwd=repo,
        input=source,
        text=True,
        stdout=PIPE,
        check=True,
        timeout=30,
        env={
            key: value
            for key, value in os.environ.items()
            if not key.startswith("HADOLINT_")
        },
    )
    for row in json.loads(result.stdout):
        yield row["code"], f"line {row['line']}: {row['message']}"


def check(repo):
    paths = dockerfiles(repo)
    if not paths:
        return ["No tracked Dockerfiles found"]
    errors = list(coverage_errors(repo, paths))
    if errors:
        return errors
    for path in paths:
        source = (repo / path).read_text(encoding="utf-8")
        findings = (*lint_findings(repo, source), *template_findings(source))
        errors += [f"{path}: {rule}: {message}" for rule, message in findings]
    return errors


if __name__ == "__main__":
    errors = check(ROOT)
    for error in errors:
        print(error, file=sys.stderr)
    raise SystemExit(int(bool(errors)))
