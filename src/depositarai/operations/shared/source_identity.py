"""Shared release identity; refuse dirty production bytes without leaking
output.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

MAX_OUTPUT_BYTES = 64 * 1024
# Runtime and every currently used operator helper, not research/data
# artifacts.
SOURCE_PATHS = (
    "Makefile",
    "src",
    "web",
    "deploy",
    "scripts/depositarai.py",
)


def run_captured_command(
    argv: Sequence[str], *, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run a command with a timeout and return its unchecked text output."""
    return subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )


def _output(
    runner: Callable[..., subprocess.CompletedProcess[str]], argv: list[str]
):
    try:
        result = runner(argv, timeout=15)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("product_source_unavailable") from error
    if (
        result.returncode != 0
        or type(result.stdout) is not str
        or len(result.stdout.encode("utf-8")) > MAX_OUTPUT_BYTES
    ):
        raise ValueError("product_source_unavailable")
    return result.stdout.strip()


def require_clean_revision(
    repo_root: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> str:
    """Return one exact clean Git revision; no mutation, shell, or raw errors.

    runner(argv, *, timeout) returns CompletedProcess. Secrets/runtime mounts
    are ignored and never read; untracked production source is intentionally
    included rather than silently omitted from release.
    """
    runner = run_captured_command if runner is None else runner
    root = str(Path(repo_root))
    # Git refuses a checkout of another user, but releases belong to root.
    prefix = ["git", "-c", f"safe.directory={root}", "-C", root]
    revision = _output(runner, prefix + ["rev-parse", "HEAD"])
    if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        raise ValueError("product_source_revision_invalid")
    # Git searches parent directories. The paths below must be relative
    # to the checkout that supplied this revision.
    top = _output(runner, prefix + ["rev-parse", "--show-toplevel"])
    if Path(top) != repo_root.resolve():
        raise ValueError("product_source_unavailable")
    if _output(
        runner,
        prefix
        + [
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--",
            *SOURCE_PATHS,
        ],
    ):
        raise ValueError("product_source_dirty")
    return revision
