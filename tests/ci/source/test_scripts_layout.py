"""Keep scripts grouped and limit the amount of shell glue."""

import os
import re
import subprocess
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root

ENTRY_POINT = "scripts/depositarai.py"
SHELL_LIMIT = 100
SHELL_SHEBANG = re.compile(
    rb"#![ \t]*(?:(?:\S*/)?env[ \t]+(?:-S[ \t]+)?)?"
    rb"(?:\S*/)?(?:sh|bash)(?:\s|$)"
)
CI_SCRIPTS = "scripts/ci/"
COMMENT = re.compile(r"(?m)^\s*(?:#|//).*$")
CI_IMPORT = re.compile(
    r"from scripts\.ci[\w.]* import (?:\([^)]*\)|.*)|scripts\.ci\.[\w.]+"
)
DOCUMENTED_COMMAND = re.compile(
    r"(?:bash|python3?) (?:-\S+ )*(scripts/[\w./-]+)"
)
GUIDANCE = (
    "Put new CI helpers in scripts/ci/. Put logic in the Python package. "
    "Keep shell as glue with at most 100 lines."
)
# These programs must run without an install, so they find the package or the
# checkout themselves. Other code relies on the install or on PYTHONPATH.
PATH_PROGRAMS = {
    "scripts/ci/runner/ci_image.py",
    "scripts/ci/runner/ci_job.py",
    "scripts/ci/github/contribution.py",
    "scripts/ci/github/fix_forward_rate.py",
    "scripts/ci/github/merge_pr.py",
    "scripts/ci/github/old_images.py",
    "scripts/ci/images/runtime_imports.py",
    "scripts/ci/source/secret_scan.py",
    "scripts/ci/runner/unittest_proof.py",
    "scripts/depositarai.py",
    "scripts/operations/heartbeat.py",
}
PATH_CHANGE = r"sys\.path(\.(insert|append|extend)|\[[^]]*\] *=| *\+?= )"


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


def _shell_lines(name: str, mode: bytes, source: bytes) -> int:
    """Count a shell script's lines, and report zero for other files."""
    if name.endswith(".sh"):
        is_shell = mode in {b"100644", b"100755"}
    else:
        is_shell = mode == b"100755" and SHELL_SHEBANG.match(source)
    return len(source.splitlines()) if is_shell else 0


def _violations(root: Path) -> list[str]:
    root = root.resolve()
    failures = []
    for name, mode in sorted(_tracked_scripts(root).items()):
        if name.count("/") == 1 and name != ENTRY_POINT:
            failures.append(f"{name} is a top-level file. {GUIDANCE}")
        path = root / name
        if path.resolve() != path or not path.is_file():
            continue
        lines = _shell_lines(name, mode, path.read_bytes())
        if lines > SHELL_LIMIT:
            failures.append(f"{name} has {lines} lines. {GUIDANCE}")
    return failures


def _calls(path: str, source: str) -> set[str]:
    """Name the files and modules that a file runs, reads or imports."""
    if path.endswith(".md"):
        return {
            Path(command).name
            for command in DOCUMENTED_COMMAND.findall(source)
        }
    source = COMMENT.sub("", source)
    modules = re.findall(r"\w+", " ".join(CI_IMPORT.findall(source)))
    return {f"{module}.py" for module in modules} | set(
        re.findall(r"[\w.-]+\.\w+", source)
    )


def _uncalled(root: Path) -> list[str]:
    """List the CI files that no command outside the tests reaches."""
    scripts = _git(root, "ls-files", "-z", "--", CI_SCRIPTS)
    users = _git(root, "grep", "-lz", "scripts[./]ci", "--", ":!tests")
    calls = {
        path: _calls(path, (root / path).read_text(errors="replace"))
        for path in os.fsdecode(scripts + users).split("\0")[:-1]
        if (root / path).is_file()
    }
    pending = [
        path
        for path in calls
        if not path.startswith(CI_SCRIPTS) or path == CI_SCRIPTS + "jobs.toml"
    ]
    reached = set(pending)
    while pending:
        names = calls[pending.pop()]
        found = {path for path in calls if Path(path).name in names} - reached
        reached |= found
        pending.extend(found)
    return sorted(
        path
        for path in calls.keys() - reached
        if not path.endswith((".md", ".gitignore"))
    )


def test_every_ci_script_has_a_caller():
    uncalled = _uncalled(repository_root())
    assert not uncalled, f"Delete or call these files: {uncalled}"


def test_an_uncalled_script_is_found_through_other_uncalled_scripts(
    script_repo,
):
    for name, source in {
        "scripts/ci/jobs.toml": "command = 'bash scripts/ci/run/lint.sh'",
        "scripts/ci/run/lint.sh": "python3 -m scripts.ci.source.size",
        "scripts/ci/source/size.py": (
            "from scripts.ci.source import (\n    names,\n)\n"
        ),
        "scripts/ci/source/names.py": "# See also comment.sh.\n",
        "scripts/ci/comment.sh": "",
        "scripts/ci/first.sh": "bash scripts/ci/second.sh",
        "scripts/ci/second.sh": "bash scripts/ci/first.sh",
        "scripts/ci/by_hand.py": "",
        "tests/ci/test_first.py": "run('scripts/ci/first.sh')",
        "docs/guide.md": "`python3 -B scripts/ci/by_hand.py`, not first.sh",
    }.items():
        _write(script_repo, name, source.encode())
    _git(script_repo, "add", "--all")
    assert _uncalled(script_repo) == [
        "scripts/ci/comment.sh",
        "scripts/ci/first.sh",
        "scripts/ci/second.sh",
    ]


def test_scripts_layout():
    failures = _violations(repository_root())
    assert not failures, "\n".join(failures)


def test_only_known_programs_change_the_import_path():
    listing = _git(
        repository_root(), "grep", "-lE", PATH_CHANGE, "--", ".", ":!tests"
    )
    assert set(listing.decode().splitlines()) == PATH_PROGRAMS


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


def test_only_the_entry_point_is_at_the_top_level(script_repo):
    added = "scripts/new helper.py"
    _write(script_repo, ENTRY_POINT, b"")
    _git(script_repo, "add", "--all")
    _write(script_repo, added, b"")
    _write(script_repo, "scripts/ci/untracked.sh", b":\n" * 101)
    assert _violations(script_repo) == []

    _git(script_repo, "add", "--", added)
    assert _violations(script_repo) == [
        f"{added} is a top-level file. {GUIDANCE}"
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
    expected = [f"{name} has {lines} lines. {GUIDANCE}"]
    violations = _violations(script_repo)
    assert violations == (expected if rejected else [])
