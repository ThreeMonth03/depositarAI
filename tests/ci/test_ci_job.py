"""Exercise the job launcher with an isolated checkout and manifest."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.ci.ci_job import MANIFEST
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
ROOT = repository_root()


@pytest.fixture
def launcher(tmp_path):
    manifest = tmp_path / MANIFEST
    manifest.parent.mkdir(parents=True)
    shutil.copyfile(Path(__file__).parent / "fixtures/ci-job.toml", manifest)
    for name in (
        "ci.sh",
        "ci_invocation.py",
        "ci_job.py",
        "ci_test_counts.py",
    ):
        shutil.copyfile(ROOT / "scripts/ci" / name, manifest.parent / name)

    def run(*args):
        return subprocess.run(
            ["bash", str(manifest.parent / "ci.sh"), *args],
            cwd=tmp_path.parent,
            env={**os.environ, "CI_TEST_VALUE": "literal value"},
            capture_output=True,
            text=True,
            check=False,
        )

    return run


def test_job_logs_command_and_preserves_cwd_and_env(launcher, tmp_path):
    result = launcher("probe")
    assert result.returncode == 7
    assert result.stdout.splitlines()[0].startswith("probe: printf")
    assert result.stdout.splitlines()[1:] == [
        str(tmp_path.parent),
        "literal value",
    ]


def test_job_uses_local_command_when_requested(launcher):
    result = launcher("--local", "probe")
    assert result.returncode == 0
    assert result.stdout == "probe: echo local\nlocal\n"


@pytest.mark.parametrize(
    ("job", "message"),
    [("unknown", "unknown CI job ID"), ("hosted", "has no command")],
)
def test_job_reports_bad_id(launcher, job, message):
    result = launcher(job)
    assert result.returncode == 1
    assert message in result.stderr
