"""Read which files differ between two commits, for the choice of checks."""

import re
import subprocess

SHA = re.compile(r"[0-9a-f]{40}")
# The caller must keep every check for each of these.
UNREADABLE = (OSError, subprocess.SubprocessError, ValueError)


def git(cwd, *arguments):
    return subprocess.check_output(
        ["git", *arguments], cwd=cwd, stderr=subprocess.PIPE, timeout=10
    )


def changed_paths(cwd, base, head, *, merge_commit=False):
    """Return the changed files, if the checkout stands at this comparison."""
    if not all(SHA.fullmatch(value) for value in (base, head)):
        raise ValueError("Missing PR commit SHA")
    # Git would also compare a tree, or a tag that names a commit.
    parent = "HEAD^1" if merge_commit else base + "^{commit}"
    commits = git(cwd, "rev-parse", "HEAD", parent).decode().splitlines()
    if commits != [head, base]:
        raise ValueError("Checkout does not match the scope comparison")
    # A rename is a deletion and an addition. Both paths can affect checks.
    raw = git(cwd, "diff", "--name-only", "--no-renames", "-z", base, head)
    if len(raw) > 1024**2 or (raw and not raw.endswith(b"\0")):
        raise ValueError("Invalid PR diff")
    return raw.decode().split("\0")[:-1]
