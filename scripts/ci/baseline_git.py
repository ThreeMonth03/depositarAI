"""Read the comparison base and changed paths for CI baselines."""

import os
import subprocess
from pathlib import Path


def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    ).stdout


def merge_base(repo: Path, ref: str) -> str:
    return git(repo, "merge-base", "--", ref, "HEAD").decode().strip()


def changed_paths(repo: Path, revisions: str) -> set[str]:
    # Without rename detection, the diff lists both ends of a move.
    paths = git(
        repo, "diff", "--name-only", "-z", "--no-renames", revisions, "--"
    )
    return {os.fsdecode(path) for path in paths.split(b"\0")[:-1]}
