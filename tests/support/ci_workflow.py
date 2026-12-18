"""Inspect the programs reached by workflow steps in CI contract tests."""

from functools import cache
from pathlib import Path

from scripts.ci.ci_job import manifest

ROOT = Path(__file__).resolve().parents[2]


@cache
def jobs() -> dict:
    return manifest(ROOT)


def workflow_program(run: str) -> str:
    """Resolve a hosted call to the shell text it runs."""
    prefix = "bash scripts/ci/ci.sh "
    if not run.startswith(prefix):
        return run
    command = jobs()[run.removeprefix(prefix)]["command"]
    if command.startswith("bash -e scripts/ci/"):
        return (ROOT / command.removeprefix("bash -e ")).read_text()
    return command
