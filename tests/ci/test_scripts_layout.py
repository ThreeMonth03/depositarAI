"""Keep new scripts grouped and limit the amount of shell glue."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import tomllib

from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

BASELINE = Path(__file__).with_name("scripts_layout.toml")
SHELL_LIMIT = 100
SHELL_SHEBANG = re.compile(
    rb"#![ \t]*(?:(?:\S*/)?env[ \t]+(?:-S[ \t]+)?)?"
    rb"(?:\S*/)?(?:sh|bash)(?:\s|$)"
)
GUIDANCE = (
    "Put new CI helpers in scripts/ci/. Put logic in the Python package. "
    "Keep shell as glue with at most 100 lines."
)


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, timeout=10
    ).stdout


def _tracked_scripts(root: Path) -> dict[str, bytes]:
    entries = _git(root, "ls-files", "--stage", "-z", "--", "scripts/")
    tracked = {}
    for entry in entries.split(b"\0")[:-1]:
        metadata, path = entry.split(b"\t", 1)
        mode, _, stage = metadata.split()
        if stage == b"0" and mode != b"160000":
            tracked[os.fsdecode(path)] = mode
    return tracked


def _shell_line_count(root: Path, name: str, mode: bytes) -> int | None:
    has_shell_suffix = name.endswith(".sh")
    if mode != b"100755" and (mode != b"100644" or not has_shell_suffix):
        return None
    path = root / name
    if path.resolve() != path or not path.is_file():
        return None
    with path.open("rb") as script:
        if not has_shell_suffix:
            if not SHELL_SHEBANG.match(script.readline()):
                return None
            script.seek(0)
        return sum(1 for _ in script)


def _violations(
    root: Path, top_level: list[str], shell_exceptions: dict[str, int]
) -> list[str]:
    root = root.resolve()
    tracked = _tracked_scripts(root)
    tracked_top_level = {name for name in tracked if name.count("/") == 1}
    failures = [
        f"{name} is a new top-level file. {GUIDANCE}"
        for name in sorted(tracked_top_level.difference(top_level))
    ]
    shell_lines = {
        name: lines
        for name, mode in tracked.items()
        if (lines := _shell_line_count(root, name, mode)) is not None
    }
    for name, lines in shell_lines.items():
        limit = shell_exceptions.get(name, SHELL_LIMIT)
        if lines > limit:
            failures.append(
                f"{name} has {lines} lines (limit {limit}). {GUIDANCE}"
            )
    for name in sorted(shell_exceptions.keys() - shell_lines.keys()):
        failures.append(
            f"{name} is no longer a tracked shell script. "
            f"Remove its entry from {BASELINE.name}. {GUIDANCE}"
        )
    return failures


def test_scripts_layout():
    with BASELINE.open("rb") as baseline:
        limits = tomllib.load(baseline)
    failures = _violations(repository_root(), **limits)
    assert not failures, "\n".join(failures)


@pytest.fixture
def script_repo(tmp_path):
    _git(tmp_path, "init", "--quiet")
    return tmp_path


def _write(root, name, content, *, executable=False):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(0o755 if executable else 0o644)
    return path


def test_new_top_level_file_requires_tracking_to_fail(script_repo):
    frozen = "scripts/existing.py"
    added = "scripts/new helper.py"
    _write(script_repo, frozen, b"")
    _write(script_repo, added, b"")
    _write(script_repo, "scripts/ci/untracked.sh", b":\n" * 101)
    _git(script_repo, "add", "--", frozen)
    assert _violations(script_repo, [frozen], {}) == []

    _git(script_repo, "add", "--", added)
    assert _violations(script_repo, [frozen], {}) == [
        f"{added} is a new top-level file. {GUIDANCE}"
    ]


@pytest.mark.parametrize(
    ("name", "first_line", "executable", "lines", "rejected"),
    [
        ("glue.sh", b":", False, 100, False),
        ("glue.sh", b":", False, 101, True),
        ("glue", b"#!/bin/sh -e", True, 101, True),
        ("glue", b"#!/usr/bin/env bash", True, 101, True),
        ("glue", b"#!/usr/bin/env -S bash -e", True, 101, True),
        ("source", b"#!/bin/sh", False, 101, False),
        ("helper", b"#!/usr/bin/env python3", True, 101, False),
    ],
)
def test_nested_shell_script_limit(
    script_repo, name, first_line, executable, lines, rejected
):
    name = f"scripts/ci/nested/{name}"
    content = b"\n".join([first_line] + [b":"] * (lines - 1))
    _write(script_repo, name, content, executable=executable)
    _git(script_repo, "add", "--", name)
    expected = [f"{name} has {lines} lines (limit 100). {GUIDANCE}"]
    assert _violations(script_repo, [], {}) == (expected if rejected else [])


def test_shell_exception_cannot_grow_past_its_ceiling(script_repo):
    name = "scripts/ci/legacy.sh"
    path = _write(script_repo, name, b":\n" * 102)
    _git(script_repo, "add", "--", name)
    exceptions = {name: 102}
    assert _violations(script_repo, [], exceptions) == []

    path.write_bytes(b":\n" * 101)
    assert _violations(script_repo, [], exceptions) == []

    path.write_bytes(b":\n" * 103)
    assert _violations(script_repo, [], exceptions) == [
        f"{name} has 103 lines (limit 102). {GUIDANCE}"
    ]


@pytest.mark.parametrize("tracked", [False, True])
def test_missing_or_untracked_shell_exception_is_stale(script_repo, tracked):
    name = "scripts/ci/legacy.sh"
    path = _write(script_repo, name, b":\n" * 102)
    _git(script_repo, "add", "--", name)
    if tracked:
        path.unlink()
    else:
        _git(script_repo, "rm", "--cached", "--quiet", "--", name)
    assert _violations(script_repo, [], {name: 102}) == [
        f"{name} is no longer a tracked shell script. "
        f"Remove its entry from {BASELINE.name}. {GUIDANCE}"
    ]
