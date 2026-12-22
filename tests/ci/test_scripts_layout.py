"""Keep new scripts grouped and limit the amount of shell glue.

The merge base supplies the allowed top-level files and longer shell scripts.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

from scripts.ci.duplication import renamed_paths
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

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


def _base_scripts(root: Path, base: str) -> dict[str, bytes]:
    entries = _git(root, "ls-tree", "-rz", base, "--", "scripts/")
    return {
        os.fsdecode(path): metadata.split()[0]
        for metadata, path in (
            entry.split(b"\t", 1) for entry in entries.split(b"\0")[:-1]
        )
    }


def _shell_lines(name: str, mode: bytes, source: bytes) -> int:
    """Count a shell script's lines, and report zero for other files."""
    if name.endswith(".sh"):
        is_shell = mode in {b"100644", b"100755"}
    else:
        is_shell = mode == b"100755" and SHELL_SHEBANG.match(source)
    return len(source.splitlines()) if is_shell else 0


def _violations(root: Path, ref: str) -> list[str]:
    root = root.resolve()
    base = _git(root, "merge-base", "--", ref, "HEAD").decode().strip()
    inherited = _base_scripts(root, base)
    old_names = {new: old for old, new in renamed_paths(root, base).items()}
    failures = []
    for name, mode in sorted(_tracked_scripts(root).items()):
        old = old_names.get(name, name)
        if name.count("/") == 1 and (
            old not in inherited or old.count("/") != 1
        ):
            failures.append(f"{name} is a new top-level file. {GUIDANCE}")
        path = root / name
        if path.resolve() != path or not path.is_file():
            continue
        lines, limit = _shell_lines(name, mode, path.read_bytes()), SHELL_LIMIT
        if lines > limit and old in inherited:
            source = _git(root, "show", f"{base}:{old}")
            limit = max(limit, _shell_lines(old, inherited[old], source))
        if lines > limit:
            failures.append(
                f"{name} has {lines} lines (limit {limit}). {GUIDANCE}"
            )
    return failures


def test_scripts_layout():
    failures = _violations(
        repository_root(), os.environ.get("BASE_SHA") or "origin/main"
    )
    assert not failures, "\n".join(failures)


@pytest.fixture
def script_repo(tmp_path):
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "config", "user.name", "Fixture")
    _git(tmp_path, "config", "user.email", "fixture@example.test")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _commit(tmp_path)
    return tmp_path


def _commit(root, message="Fixture"):
    _git(root, "commit", "--quiet", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD").decode().strip()


def _write(root, name, content, *, executable=False):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(0o755 if executable else 0o644)
    return path


def test_new_top_level_file_requires_tracking_to_fail(script_repo):
    existing = "scripts/existing.py"
    added = "scripts/new helper.py"
    _write(script_repo, existing, b"")
    _git(script_repo, "add", "--", existing)
    base = _commit(script_repo)
    _write(script_repo, added, b"")
    _write(script_repo, "scripts/ci/untracked.sh", b":\n" * 101)
    assert _violations(script_repo, base) == []

    _git(script_repo, "add", "--", added)
    failure = [f"{added} is a new top-level file. {GUIDANCE}"]
    assert _violations(script_repo, base) == failure
    # Removing one top-level file does not make room for another.
    _git(script_repo, "rm", "--quiet", "--", existing)
    assert _violations(script_repo, base) == failure


def test_only_a_top_level_file_can_be_renamed_to_the_top_level(script_repo):
    content = "".join(f"VALUE_{index} = {index}\n" for index in range(20))
    _write(script_repo, "scripts/old.py", content.encode())
    _write(script_repo, "scripts/ci/nested.py", content.encode() * 2)
    _git(script_repo, "add", "--all")
    base = _commit(script_repo)
    _git(script_repo, "mv", "scripts/old.py", "scripts/new.py")
    _commit(script_repo)
    assert _violations(script_repo, base) == []

    _git(script_repo, "mv", "scripts/ci/nested.py", "scripts/nested.py")
    _commit(script_repo)
    assert _violations(script_repo, base) == [
        f"scripts/nested.py is a new top-level file. {GUIDANCE}"
    ]


def test_a_missing_merge_base_fails(script_repo):
    base = _commit(script_repo)
    _git(script_repo, "checkout", "--quiet", "--orphan", "unrelated")
    _commit(script_repo, "Unrelated history")
    for ref in (base, "0" * 40, "origin/main"):
        with pytest.raises(subprocess.CalledProcessError):
            _violations(script_repo, ref)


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
    violations = _violations(script_repo, "HEAD")
    assert violations == (expected if rejected else [])


def test_a_long_shell_script_can_only_shrink(script_repo):
    name = "scripts/ci/legacy.sh"
    other = "scripts/ci/other.sh"
    path = _write(script_repo, name, b":\n" * 102)
    _write(script_repo, other, b":\n" * 110)
    _git(script_repo, "add", "--all")
    base = _commit(script_repo)
    assert _violations(script_repo, base) == []

    path.write_bytes(b":\n" * 101)
    assert _violations(script_repo, base) == []

    # A script fails when it grows, even while another one shrinks.
    path.write_bytes(b":\n" * 103)
    _write(script_repo, other, b":\n" * 90)
    assert _violations(script_repo, base) == [
        f"{name} has 103 lines (limit 102). {GUIDANCE}"
    ]


def test_a_shell_allowance_follows_only_a_recognized_rename(script_repo):
    content = b"".join(b": line %d\n" % index for index in range(102))
    _write(script_repo, "scripts/ci/old.sh", content)
    _git(script_repo, "add", "--all")
    base = _commit(script_repo)
    renamed = "scripts/ci/renamed.sh"
    _git(script_repo, "mv", "scripts/ci/old.sh", renamed)
    _commit(script_repo)
    assert _violations(script_repo, base) == []

    # Rewritten beyond Git's similarity threshold, the file is new.
    _write(script_repo, renamed, b"true\n" * 102)
    _git(script_repo, "add", "--all")
    _commit(script_repo)
    assert _violations(script_repo, base) == [
        f"{renamed} has 102 lines (limit 100). {GUIDANCE}"
    ]
