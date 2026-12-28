"""Exercise the job launcher with an isolated checkout and manifest."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner.ci_job import MANIFEST

ROOT = repository_root()
PACKAGES = ROOT / "scripts/ci/install/packages.sh"


@pytest.fixture
def launcher(tmp_path):
    manifest = tmp_path / MANIFEST
    manifest.parent.mkdir(parents=True)
    shutil.copyfile(
        Path(__file__).parents[1] / "fixtures/ci-job.toml", manifest
    )
    source = ROOT / "scripts/ci"
    shutil.copyfile(source / "ci.sh", manifest.parent / "ci.sh")
    shutil.copytree(source / "runner", manifest.parent / "runner")

    # Say what the installer compares, and find no difference.
    installer = manifest.parent / "install/packages.sh"
    installer.parent.mkdir()
    installer.write_text('echo "compare: $*"\n')

    def run(*args, packages=""):
        variables = {"CI_TEST_VALUE": "literal value", "CI_ENV": packages}
        return subprocess.run(
            ["bash", "scripts/ci/ci.sh", *args],
            cwd=tmp_path,
            env={**os.environ, **variables},
            capture_output=True,
            text=True,
            check=False,
        )

    return run


def test_summary_appends_only_the_last_useful_lines(
    launcher, tmp_path, monkeypatch
):
    summary = tmp_path / "summary"
    summary.write_text("earlier\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    command = r"""seq 16
printf '\033[31m%s\033[0m\n' 'CI_TEST_COUNTS {}' 'lint passed.'
echo -e 'docs skipped\n  '
printf '%0301d\n' 0 >&2
exit 7"""
    (tmp_path / MANIFEST).write_text(f"[jobs.lint]\ncommand = '''{command}'''")
    result = launcher("lint")
    assert result.returncode == 7
    assert "\033[31m" in result.stdout
    lines = summary.read_text().splitlines()
    assert lines[:4] == ["earlier", "", "```", "lint"]
    assert lines[-17:-2] == [*map(str, range(3, 17)), "0" * 300]
    assert lines[-2:] == ['make ci-dev LANES="lint"', "```"]


@pytest.mark.parametrize("lane", ["public-diff", "secret-scan"])
def test_sensitive_summary_omits_output(launcher, tmp_path, monkeypatch, lane):
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    (tmp_path / MANIFEST).write_text(
        f'[jobs.{lane}]\ncommand = "echo private; exit 7"'
    )
    assert launcher(lane).returncode == 7
    expected = [lane, f'make ci-dev LANES="{lane}"']
    assert summary.read_text().splitlines()[2:-1] == expected


def test_summary_hides_indented_counts_and_keeps_code_blocks_intact(
    launcher, tmp_path, monkeypatch
):
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    command = "echo '  CI_TEST_COUNTS {}'; echo '```'; exit 1"
    (tmp_path / MANIFEST).write_text(f'[jobs.lint]\ncommand = "{command}"')
    assert launcher("lint").returncode == 1
    lines = summary.read_text().splitlines()
    assert lines[1] == lines[-1] == "~~~"
    assert "```" in lines
    assert "CI_TEST_COUNTS" not in summary.read_text()


def test_summary_is_optional(launcher, tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    assert launcher("--local", "probe").returncode == 0
    assert not (tmp_path / "summary").exists()
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path))
    assert launcher("probe").returncode == 7


def test_an_old_python_gets_a_reason_instead_of_a_traceback(
    launcher, tmp_path
):
    # Python 3.9 has no tomllib. A module that isn't there stands in for that.
    (tmp_path / "tomllib.py").write_text("raise ModuleNotFoundError\n")
    result = launcher("probe")
    assert result.returncode == 1
    assert result.stderr == (
        "This command needs Python 3.11 or newer as python3.\n"
    )


def test_job_logs_command_and_preserves_cwd_and_env(launcher, tmp_path):
    result = launcher("probe")
    assert result.returncode == 7
    assert result.stdout.splitlines()[0].startswith("probe: printf")
    assert result.stdout.splitlines()[1:] == [
        str(tmp_path),
        "literal value",
    ]


@pytest.mark.parametrize("options", [[], ["--local"]])
def test_a_job_fails_in_the_middle_of_a_pipe(launcher, options):
    assert launcher(*options, "pipe").returncode == 1


def test_a_job_starts_only_with_complete_packages(launcher, tmp_path):
    for options, name in ((["--local"], "checks"), ([], "docs")):
        job = "probe" if options else "packages"
        result = launcher(*options, job, packages="/packages")
        compared, _, output = result.stdout.splitlines()
        assert compared == f"compare: --check /packages {name}"
    assert output.startswith("/packages/docs/bin:")
    (tmp_path / "scripts/ci/install/packages.sh").write_text("exit 1\n")
    result = launcher("packages", packages="/packages")
    assert result.returncode == 1
    assert not result.stdout


def test_a_missing_package_is_named(tmp_path):
    command = ["bash", PACKAGES, "--check", tmp_path, "release"]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1
    # The scripts of a release read YAML.
    assert " + pyyaml==" in result.stderr
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("checks", "The command without --check installs it."),
        ("web", "only the packages checks, docs and release"),
        ("dev", "only the packages checks, docs and release"),
        ("checks web", "only the packages checks, docs and release"),
    ],
)
def test_a_comparison_installs_nothing(tmp_path, name, message):
    """Neither uv nor npm, for which PATH has stand-ins that fail."""
    bin_dir, packages = tmp_path / "bin", tmp_path / "packages"
    bin_dir.mkdir()
    for program in ("uv", "npm", "curl"):
        stand_in = bin_dir / program
        stand_in.write_text(f"#!/bin/sh\ntouch {tmp_path}/called-{program}\n")
        stand_in.chmod(0o755)
    result = subprocess.run(
        ["bash", PACKAGES, "--check", packages, *name.split()],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    assert result.returncode in {1, 2}
    assert message in result.stderr
    assert {path.name for path in tmp_path.iterdir()} <= {"bin", "called-uv"}


def test_job_uses_local_command_when_requested(launcher):
    result = launcher("--local", "probe")
    assert result.returncode == 0
    assert result.stdout == "probe: echo local\nlocal\n"


@pytest.mark.parametrize("options", [(), ("--local",)])
def test_an_offline_check_has_no_network_anywhere(launcher, options):
    assert launcher("online").stdout.endswith("connected\n")
    result = launcher(*options, "offline")
    assert result.returncode == 1
    assert "PermissionError" in result.stdout + result.stderr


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


def test_a_description_that_nobody_can_read_fails(tmp_path):
    event = tmp_path / "event.json"
    event.write_text("{")
    result = run_repository_job(
        "public-description", GITHUB_EVENT_PATH=str(event)
    )
    assert result.returncode != 0


def test_the_docs_build_uses_and_removes_a_temporary_folder(tmp_path):
    program = tmp_path / "python3"
    program.write_text(
        "#!/bin/sh\n"
        f'[ "$1" = -m ] || exec "{sys.executable}" "$@"\necho finished\n'
    )
    program.chmod(0o700)
    scratch = tmp_path / "scratch"
    path = f"{tmp_path}:{os.environ['PATH']}"
    variables = {"CI_ENV": "", "PATH": path, "TMPDIR": str(scratch)}
    result = run_repository_job("docs", **variables)
    assert result.returncode == 1
    assert "finished" not in result.stdout
    scratch.mkdir()
    result = run_repository_job("docs", **variables)
    assert result.returncode == 0
    assert "finished" in result.stdout
    assert not list(scratch.iterdir())
