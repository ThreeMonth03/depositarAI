"""Exercise the type-baseline policy against small Git histories."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci.baseline_git import git

pytestmark = pytest.mark.unit

CHECK = (
    Path(__file__).resolve().parents[3] / "scripts/ci/typecheck-baseline.py"
)
BASELINE = ".basedpyright/baseline.json"
SOURCE = "sample file.py"
OTHER = "other.py"
ENTRY = {
    "code": "reportArgumentType",
    "range": {"startColumn": 4, "endColumn": 9, "lineCount": 1},
}


def write_baseline(repo, files):
    (repo / BASELINE).write_text(
        json.dumps(
            {"files": {f"./{name}": rows for name, rows in files.items()}}
        ),
        encoding="utf-8",
    )


def commit(repo):
    git(repo, "add", "-A")
    git(
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.test",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--quiet",
        "-m",
        "Fixture",
    )


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "--quiet", "-b", "main")
    (tmp_path / SOURCE).write_text(
        "value: int = 'fixture'\n", encoding="utf-8"
    )
    (tmp_path / OTHER).write_text("value = 1\n", encoding="utf-8")
    (tmp_path / BASELINE).parent.mkdir()
    write_baseline(tmp_path, {SOURCE: [ENTRY]})
    commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    return tmp_path


def check(repo, *args):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(CHECK), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def test_untouched_file_with_debt_passes(repo):
    (repo / OTHER).write_text("value = 2\n", encoding="utf-8")
    commit(repo)

    assert check(repo).returncode == 0


def test_touched_file_with_debt_fails_without_source_text(repo):
    (repo / SOURCE).write_text(
        "value: int = 'synthetic source marker'\n", encoding="utf-8"
    )
    commit(repo)

    result = check(repo, "--base", "origin/main")
    assert result.returncode == 1
    assert (
        f"{SOURCE!r}: clear 1 remaining type-baseline entries" in result.stderr
    )
    assert "synthetic source marker" not in result.stderr


def test_touched_file_with_no_remaining_debt_passes(repo):
    (repo / SOURCE).write_text("value: int = 1\n", encoding="utf-8")
    write_baseline(repo, {})
    commit(repo)

    assert check(repo).returncode == 0


def test_rename_requires_clearing_the_old_and_new_paths(repo):
    renamed = "renamed.py"
    git(repo, "mv", SOURCE, renamed)

    stale = check(repo)
    assert stale.returncode == 1
    assert (
        f"{SOURCE!r}: clear 1 remaining type-baseline entries" in stale.stderr
    )

    write_baseline(repo, {renamed: [ENTRY]})
    commit(repo)
    moved = check(repo)
    assert moved.returncode == 1
    assert f"{renamed!r}: 1 added type-baseline entries" in moved.stderr

    write_baseline(repo, {})
    assert check(repo).returncode == 0


def test_deleted_file_with_baseline_entry_removed_passes(repo):
    git(repo, "rm", SOURCE)
    write_baseline(repo, {})
    commit(repo)

    assert check(repo).returncode == 0


@pytest.mark.parametrize(
    "files, expected_path",
    [
        ({SOURCE: [ENTRY, ENTRY]}, SOURCE),
        ({OTHER: [ENTRY]}, OTHER),
        ({SOURCE: [{**ENTRY, "code": "reportAssignmentType"}]}, SOURCE),
    ],
    ids=["duplicate", "new-path-same-total", "replacement-same-total"],
)
def test_added_entry_for_untouched_file_fails(repo, files, expected_path):
    write_baseline(repo, files)
    commit(repo)

    result = check(repo)
    assert result.returncode == 1
    assert f"{expected_path!r}: 1 added type-baseline entries" in result.stderr


def test_uses_merge_base_when_target_branch_has_advanced(repo):
    (repo / SOURCE).write_text("value: int = 1\n", encoding="utf-8")
    write_baseline(repo, {})
    commit(repo)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "checkout", "--detach", "HEAD^")
    (repo / OTHER).write_text("value = 2\n", encoding="utf-8")
    commit(repo)

    # static-check.sh uses the positional base argument.
    assert check(repo, "origin/main").returncode == 0
