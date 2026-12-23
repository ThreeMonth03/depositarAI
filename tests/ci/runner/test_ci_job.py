"""Exercise the job launcher with an isolated checkout and manifest."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner.ci_job import MANIFEST

ROOT = repository_root()


@pytest.fixture
def launcher(tmp_path):
    manifest = tmp_path / MANIFEST
    manifest.parent.mkdir(parents=True)
    shutil.copyfile(
        Path(__file__).parents[1] / "fixtures/ci-job.toml", manifest
    )
    for name in (
        "ci.sh",
        "runner/ci_job.py",
        "runner/ci_test_counts.py",
    ):
        (manifest.parent / name).parent.mkdir(exist_ok=True)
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


def run_repository_job(name, **variables):
    return subprocess.run(
        ["bash", ROOT / "scripts/ci/ci.sh", name],
        cwd=ROOT,
        env={**os.environ, "GITHUB_EVENT_NAME": "", **variables},
        capture_output=True,
        text=True,
        check=False,
    )


OTHER_REPOSITORY = """{
  "repository": {"full_name": "other/name"},
  "pull_request": {"body": ""}
}"""


@pytest.mark.parametrize("source", ["{", OTHER_REPOSITORY])
def test_an_unusable_saved_event_fails(tmp_path, source):
    event = tmp_path / "event.json"
    event.write_text(source)
    result = run_repository_job(
        "contribution", PR_EVENT=str(event), GITHUB_REPOSITORY=""
    )
    assert result.returncode == 2
    assert "event_invalid" in result.stdout


def test_the_website_check_compares_only_with_a_commit(tmp_path):
    for name in ("python3", "npm"):
        (tmp_path / name).write_text('#!/bin/sh\necho "$@"\n')
        (tmp_path / name).chmod(0o700)
    path = f"{tmp_path}:{os.environ['PATH']}"
    result = subprocess.run(
        ["bash", ROOT / "scripts/ci/web/web-static.sh"],
        cwd=ROOT,
        env={**os.environ, "PATH": path, "BASE_SHA": "HEAD^{tree}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "--eslint-baseline" not in result.stdout


def test_the_docs_build_uses_and_removes_a_temporary_folder(tmp_path):
    program = tmp_path / "python"
    program.write_text("#!/bin/sh\necho finished\n")
    program.chmod(0o700)
    scratch = tmp_path / "scratch"
    variables = {"DOCS_PYTHON": str(program), "TMPDIR": str(scratch)}
    result = run_repository_job("docs", **variables)
    assert result.returncode == 1
    assert "finished" not in result.stdout
    scratch.mkdir()
    result = run_repository_job("docs", **variables)
    assert result.returncode == 0
    assert "finished" in result.stdout
    assert not list(scratch.iterdir())
