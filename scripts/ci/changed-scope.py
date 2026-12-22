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
        "scripts/ci/docs-env.sh",
        "dependencies/**",
        "scripts/ci/install-*.sh",
        "scripts/ci/install_python_profile.py",
        "scripts/ci/python-profiles.json",
        "scripts/ci/tools.env",
        "scripts/ci/github-env.sh",
        "mkdocs.yml",
        "Makefile",
        "scripts/ci/static-check.sh",
        ".github/workflows/docs.yml",
    ),
    "observability-offline": (
        "deploy/charts/observability/**",
        "deploy/k3s/values-metrics.yaml",
        "deploy/k3s/values-observability.yaml",
        "deploy/config/public-entry/antibot/**",
        "deploy/config/public-entry/abuse.lua",
        "search/http/**",
        "search/api/shared/admission.py",
        "dependencies/**",
        "Makefile",
        "scripts/ci/static-check.sh",
        "scripts/ci/install-*.sh",
        "scripts/ci/tools.env",
        "scripts/ci/fetch-observability-fixtures.sh",
        "scripts/ci/github-env.sh",
        "scripts/ci/observability-fixtures.sh",
        ".github/actions/checkout-tests/action.yml",
        "search/operations/deployment/public_entry/**",
        "tests/integration/public_entry/test_abuse_alerts.py",
        "tests/integration/public_entry/test_image_filesystem_alerts.py",
        "tests/integration/public_entry/test_product_health_alerts.py",
        "tests/integration/public_entry/test_observability_pipeline.py",
        "tests/unit/deployment/observability/**",
        "web/src/privacy/**",
        "docs/guide/operations.md",
        ".github/workflows/observability-offline.yml",
    ),
}
JOBS = frozenset({"private-website", *PATH_SCOPES})
SHA = re.compile(r"[0-9a-f]{40}\Z")
# Exact core-host test code that the website runner neither runs nor imports.
CORE_ONLY_TESTS = frozenset(
    {
        "tests/unit/deployment/test_ci_workflows.py",
        "tests/unit/deployment/test_product_module_boundaries.py",
        "tests/unit/deployment/test_python_lint_gate.py",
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


def validate_scopes(cwd: Path) -> None:
    tracked = subprocess.check_output(
        ["git", "ls-files", "--stage", "-z"], cwd=cwd, timeout=10
    )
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
        current = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=cwd,
            capture_output=True,
            check=True,
            timeout=10,
        )
        if current.stdout.strip().decode("ascii") != head:
            return JOBS
        # The base must itself be a commit; a tree (or a tag that peels to a
        # commit) would otherwise still be comparable by `git diff`.
        peeled = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", base + "^{commit}"],
            cwd=cwd,
            capture_output=True,
            check=True,
            timeout=10,
        )
        if peeled.stdout.strip().decode("ascii") != base:
            return JOBS
        diff = subprocess.run(
            [
                "git",
                "diff",
                "--no-renames",
                "--raw",
                "--no-abbrev",
                "-z",
                base,
                head,
                "--",
            ],
            cwd=cwd,
            capture_output=True,
            check=True,
            timeout=10,
        )
        # Without renames, a move is a removal plus an addition: both paths are
        # classified and neither counts as a content edit.
        changes = content_edits(diff.stdout)
        if changes is None or len(diff.stdout) > 1024 * 1024:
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
    cwd = Path(__file__).resolve().parents[2]
    try:
        validate_scopes(cwd)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    jobs = changed_jobs(dict(os.environ), cwd=cwd)
    print("run=" + ("true" if options.job in jobs else "false"))


if __name__ == "__main__":
    main()
