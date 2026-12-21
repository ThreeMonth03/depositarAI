"""Inspect the programs reached by workflow steps in CI contract tests."""

from functools import cache
from pathlib import Path

from scripts.ci.ci_job import manifest

ROOT = Path(__file__).resolve().parents[2]


@cache
def jobs() -> dict:
    return manifest(ROOT)


def workflow_program(run: str, *, inline_script: bool = True) -> str:
    """Resolve a hosted call, optionally reading the invoked script."""
    prefix = "bash scripts/ci/ci.sh "
    if not run.startswith(prefix):
        return run
    command = jobs()[run.removeprefix(prefix)]["command"]
    if inline_script and command.startswith("bash -e scripts/ci/"):
        return (ROOT / command.removeprefix("bash -e ")).read_text()
    return command
