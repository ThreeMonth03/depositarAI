"""Skip unrelated specialist builds; the full core CPU gate always runs."""

from __future__ import annotations

import argparse
import os
from fnmatch import fnmatchcase
from pathlib import Path

from scripts.ci.runner.changed_paths import UNREADABLE, changed_paths, git

PATH_SCOPES = {
    "docs": (
        "docs/guide/**",
        "docs/theme/**",
        "dependencies/**",
        "mkdocs*.yml",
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


def validate_scopes(cwd: Path) -> None:
    tracked = git(cwd, "ls-files", "--stage", "-z")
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


def required_jobs(paths: list[str]) -> frozenset[str]:
    required = set() if paths else {"private-website"}
    for path in paths:
        if _is_invalid_path(path):
            return JOBS
        if path == "README.md" or path.startswith("docs/"):
            continue
        # The website scope treats unknown paths as potential dependencies.
        required.add("private-website")
    required.update(
        job
        for job, patterns in PATH_SCOPES.items()
        if _matches_scope(paths, patterns)
    )
    return frozenset(required)


def changed_jobs(environment: dict[str, str], *, cwd: Path) -> frozenset[str]:
    event = environment.get("GITHUB_EVENT_NAME")
    if event not in {"pull_request", "push"}:
        return JOBS
    base = environment.get("CI_BASE_SHA", "")
    head = environment.get("CI_HEAD_SHA", "")
    try:
        required = required_jobs(changed_paths(cwd, base, head))
    except UNREADABLE:
        # Missing shallow base or an unreadable diff must never skip checks.
        return JOBS
    # Main pushes scope the handbook build and keep all other gates.
    return required | (JOBS - {"docs"}) if event == "push" else required


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=sorted(JOBS))
    options = parser.parse_args()
    cwd = Path.cwd()
    try:
        validate_scopes(cwd)
    except UNREADABLE as error:
        parser.error(str(error))
    jobs = changed_jobs(dict(os.environ), cwd=cwd)
    print("run=" + ("true" if options.job in jobs else "false"))


if __name__ == "__main__":
    main()
