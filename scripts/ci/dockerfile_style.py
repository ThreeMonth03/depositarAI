"""Lint the repository's Dockerfiles and ratchet inherited findings."""

import hashlib
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from subprocess import PIPE, run

from scripts.ci.exception_debt import debt_keys
from scripts.ci.install_policy import git
from search.operations import dockerfile
from search.operations.shared.paths import repository_root

ROOT = repository_root()
BASELINE = "scripts/ci/dockerfile-style-baseline.json"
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


def dockerfiles(repo, *tree):
    command = (
        ("ls-tree", "-r", "--name-only", "-z", *tree)
        if tree
        else ("ls-files", "-z")
    )
    paths = {Path(path) for path in git(repo, *command).split("\0") if path}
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


def _run_mount_findings(source, rows):
    try:
        dockerfile.check_run_mount_sources(source)
    except ValueError as exc:
        runs = [row.arguments for row in rows if row.command == "RUN"]
        yield (
            "run-mount-source",
            (str(exc), runs),
            "Use valid RUN flags and declared mount stages",
        )


def template_findings(source):
    lines = source.splitlines()
    syntax, check = (lines + ["", ""])[:2]
    if not SYNTAX.fullmatch(syntax) or check != "# check=error=true":
        yield "frontend", (syntax, check), "Pin syntax and set error=true"
    rows = tuple(dockerfile.instructions(source))
    for row in rows:
        if row.command == "RUN" and any(size > 5 for size in row.heredocs):
            yield (
                "run-heredoc",
                row[1:],
                f"Move RUN heredoc at line {row.number} into a file",
            )
    other_lines = "\n".join(
        line
        for line in lines
        if not SYNTAX.fullmatch(line) and not BASE_LINE.fullmatch(line)
    )
    for pin in PIN_LITERAL.finditer(other_lines):
        yield "base-outside-from", pin[0], "Pin the base in literal FROM"
    try:
        dockerfile.external_stages(source)
    except ValueError as exc:
        bases = [row.arguments for row in rows if row.command == "FROM"]
        yield "base-stage", (str(exc), bases), "Use valid digest-pinned stages"
    yield from _run_mount_findings(source, rows)
    user = final_user(source, rows)
    if not FINAL_USER.fullmatch(user):
        yield "final-user", user, "Set a numeric non-root final USER"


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
    lines = source.splitlines()
    for row in json.loads(result.stdout):
        line = row["line"]
        evidence = tuple(lines[line - 1 : line]) + (row["message"],)
        yield row["code"], evidence, f"line {line}: {row['message']}"


def scan(repo, sources):
    for path, source in sources:
        for findings in (
            lint_findings(repo, source),
            template_findings(source),
        ):
            for rule, evidence, message in findings:
                digest = hashlib.sha256(
                    json.dumps(evidence).encode()
                ).hexdigest()
                yield (path.as_posix(), rule, digest), message


def read_baseline(data):
    return Counter(
        {
            (path, rule, digest): count
            for path, key, count in debt_keys("dockerfile-style", data)
            for rule, digest in (key.split(" "),)
        }
    )


def inherited(repo, ref):
    base = git(repo, "merge-base", "--", ref, "HEAD").strip()
    if git(repo, "ls-tree", base, "--", BASELINE):
        return read_baseline(git(repo, "show", f"{base}:{BASELINE}"))
    # First adoption can only record findings already present on the base.
    sources = (
        (path, git(repo, "show", f"{base}:{path}"))
        for path in dockerfiles(repo, base)
        if DOCKER_ROOT in path.parents
    )
    return Counter(key for key, _ in scan(repo, sources))


def ratchet(findings, listed, previous):
    observed = Counter()
    for key, message in findings:
        observed[key] += 1
        path, rule, _ = key
        if observed[key] > listed[key]:
            yield f"{path}: {rule}: {message}"
    for path, rule, _ in sorted(listed - observed):
        yield f"{path}: remove stale {rule} finding from {BASELINE}"
    for path, rule, _ in sorted(listed - previous):
        yield f"{path}: {rule} grew shrink-only {BASELINE}"


def check(repo, ref):
    paths = dockerfiles(repo)
    if not paths:
        return ["No tracked Dockerfiles found"]
    errors = list(coverage_errors(repo, paths))
    if errors:
        return errors
    listed = read_baseline((repo / BASELINE).read_bytes())
    sources = (
        (path, (repo / path).read_text(encoding="utf-8")) for path in paths
    )
    return list(ratchet(scan(repo, sources), listed, inherited(repo, ref)))


if __name__ == "__main__":
    errors = check(ROOT, os.getenv("BASE_SHA") or "origin/main")
    for error in errors:
        print(error, file=sys.stderr)
    raise SystemExit(int(bool(errors)))
