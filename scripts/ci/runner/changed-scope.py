"""Skip unrelated specialist builds; the full core CPU gate always runs."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

PATH_SCOPES = {
    "docs": (
        "docs/guide/**",
        "dependencies/**",
        "mkdocs.yml",
        "scripts/ci/**",
        ".github/workflows/ci.yml",
    ),
    # The website, and the parts of search that its fixture runs.
    "private-website-browser": (
        "web/**",
        "src/depositarai/**",
        "tests/support/**",
        "deploy/config/web-nginx/website-server.conf",
        "deploy/docker/ci/**",
        "dependencies/**",
        "scripts/ci/**",
        ".github/**",
    ),
}
JOBS = frozenset({"private-website", *PATH_SCOPES})
SHA = re.compile(r"[0-9a-f]{40}\Z")
# Exact core-host test code that the website runner neither runs nor imports.
CORE_ONLY_TESTS = frozenset(
    {
        "tests/ci/runner/test_ci_workflows.py",
        "tests/deployment/test_product_module_boundaries.py",
        "tests/ci/source/test_python_lint_gate.py",
    }
)
RAW_CHANGE = re.compile(
    r":([0-7]{6}) ([0-7]{6}) [0-9a-f]{40} [0-9a-f]{40} ([ADMT])\Z"
)


def _is_invalid_path(path: str) -> bool:
    return (
        not path
        or path.startswith("/")
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or any(ord(character) < 32 for character in path)
    )


def _matches_scope(paths: list[str], patterns: tuple[str, ...]) -> bool:
    return any(
        fnmatchcase(path, pattern)
        and ("**" in pattern or path.count("/") == pattern.count("/"))
        for pattern in patterns
        for path in paths
    )


def _git(cwd: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=cwd, timeout=10)


def validate_scopes(cwd: Path) -> None:
    tracked = _git(cwd, "ls-files", "--stage", "-z")
    paths = [
        os.fsdecode(row.split(b"\t", 1)[1])
        for row in tracked.split(b"\0")
        if row.startswith(b"100")
    ]
    patterns = {pattern for scope in PATH_SCOPES.values() for pattern in scope}
    unmatched = sorted(
        pattern
        for pattern in patterns
        if not _matches_scope(paths, (pattern,))
    )
    if unmatched:
        raise ValueError(f"Scope patterns match no tracked files: {unmatched}")


def required_jobs(
    paths: list[str], verified_content_edits: frozenset[str] = frozenset()
) -> frozenset[str]:
    required = set() if paths else {"private-website"}
    for path in paths:
        if _is_invalid_path(path):
            return JOBS
        if path == "README.md" or path.startswith("docs/"):
            continue
        if path in CORE_ONLY_TESTS and path in verified_content_edits:
            continue
        # The website scope treats unknown paths as potential dependencies.
        required.add("private-website")
    required.update(
        job
        for job, patterns in PATH_SCOPES.items()
        if _matches_scope(paths, patterns)
    )
    return frozenset(required)


def content_edits(output: bytes) -> tuple[list[str], frozenset[str]] | None:
    """Return changed paths and exact files with only a 100644 content edit."""
    fields = output.decode("utf-8").split("\0")
    if fields.pop() != "" or len(fields) % 2:
        return None
    paths = fields[1::2]
    edits = set()
    for header, path in zip(fields[::2], paths):
        match = RAW_CHANGE.fullmatch(header)
        if match is None:
            return None
        old_mode, new_mode, status = match.groups()
        if status == "M" and old_mode == new_mode == "100644":
            edits.add(path)
    return paths, frozenset(edits)


def changed_jobs(environment: dict[str, str], *, cwd: Path) -> frozenset[str]:
    event = environment.get("GITHUB_EVENT_NAME")
    if event not in {"pull_request", "push"}:
        return JOBS
    base = environment.get("CI_BASE_SHA", "")
    head = environment.get("CI_HEAD_SHA", "")
    if SHA.fullmatch(base) is None or SHA.fullmatch(head) is None:
        return JOBS
    try:
        if _git(cwd, "rev-parse", "HEAD").strip().decode("ascii") != head:
            return JOBS
        # The base must itself be a commit; a tree (or a tag that peels to a
        # commit) would otherwise still be comparable by `git diff`.
        peel = ("rev-parse", "--verify", "--quiet", base + "^{commit}")
        if _git(cwd, *peel).strip().decode("ascii") != base:
            return JOBS
        options = ("--no-renames", "--raw", "--no-abbrev", "-z")
        diff = _git(cwd, "diff", *options, base, head, "--")
        # Without renames, a move is a removal plus an addition: both paths are
        # classified and neither counts as a content edit.
        changes = content_edits(diff)
        if changes is None or len(diff) > 1024 * 1024:
            return JOBS
        required = required_jobs(*changes)
        # Main pushes scope the handbook build and keep all other gates.
        return required | (JOBS - {"docs"}) if event == "push" else required
    except (OSError, subprocess.SubprocessError, UnicodeError):
        # Missing shallow base or an unreadable diff must never skip checks.
        return JOBS


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=sorted(JOBS))
    options = parser.parse_args()
    cwd = Path(__file__).resolve().parents[3]
    try:
        validate_scopes(cwd)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    jobs = changed_jobs(dict(os.environ), cwd=cwd)
    print("run=" + ("true" if options.job in jobs else "false"))


if __name__ == "__main__":
    main()
