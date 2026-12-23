"""Inspect the programs reached by workflow steps in CI contract tests."""

from functools import cache

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner.ci_job import manifest

ROOT = repository_root()


@cache
def jobs() -> dict:
    return manifest(ROOT)


def workflow_program(run: str, *, inline_script: bool = True) -> str:
    """Resolve a hosted call, optionally reading the invoked script."""
    prefix = "bash scripts/ci/ci.sh "
    if not run.startswith(prefix):
        return run
    name = run.removeprefix(prefix)
    if name == '"$SUITE"':
        return "bash scripts/ci/runner/run-pytest.sh"
    command = jobs()[name]["command"]
    if inline_script and command.startswith("bash -e scripts/ci/"):
        return (ROOT / command.removeprefix("bash -e ")).read_text()
    return command
