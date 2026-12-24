"""Run scripts/ci/images/check-api-image.sh with fake clients."""

import json
import os
import shutil
import subprocess
import sys

import pytest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
IMAGE = "sha256:" + "a" * 64


@pytest.fixture
def check(tmp_path):
    """Run the script in a copy of the scripts and return its commands."""
    root = tmp_path / "source"
    shutil.copytree(ROOT / "scripts/ci", root / "scripts/ci")
    for name in ("api/Dockerfile", "bake.json"):
        relative = f"deploy/docker/{name}"
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / relative).read_bytes())
    fixture = (ROOT / "tests/ci/fixtures/api_image_cli.py").read_text()
    commands = tmp_path / "bin"
    commands.mkdir()
    for name in ("docker", "git", "python3", "tar"):
        (commands / name).write_text(f"#!{sys.executable} -S\n{fixture}")
        (commands / name).chmod(0o700)
    trace = tmp_path / "trace.jsonl"

    def run(**environment):
        trace.unlink(missing_ok=True)
        result = subprocess.run(
            ["bash", "scripts/ci/images/check-api-image.sh"],
            cwd=root,
            env={
                **os.environ,
                "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
                "RUNNER_TEMP": str(tmp_path),
                "CI_FAKE_TRACE": str(trace),
                **environment,
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert not list(tmp_path.glob("api-image.*"))
        rows = trace.read_text().splitlines()
        return result, [json.loads(row) for row in rows]

    return run


def test_every_container_uses_the_image_id_of_this_build(check):
    result, calls = check()
    assert result.returncode == 0, result.stderr
    docker = [args for tool, *args in calls if tool == "docker"]
    builds = [args[-1] for args in docker if args[:2] == ["buildx", "bake"]]
    assert builds == ["conversation-api-context", "conversation-api"]
    runs = [args for args in docker if args[0] == "run"]
    assert len(runs) == 3
    for args in runs:
        assert IMAGE in args
        assert "none" in args


@pytest.mark.parametrize(
    "failure",
    [
        "conversation-api-context",
        "scripts.ci.images.image_context conversation-api",
        "conversation-api",
        "scripts.ci.images.api_payload verify",
        "scripts.ci.runner.unittest_proof",
    ],
)
def test_failed_check_stops_the_script(check, failure):
    result, calls = check(CI_FAKE_FAILURE=failure)
    assert result.returncode == 23, result.stderr
    assert failure in " ".join(calls[-1])


def test_mutable_image_name_is_rejected(check):
    result, calls = check(CI_FAKE_IMAGE="depositar-search-conversation:ci")
    assert result.returncode == 1, result.stderr
    assert not any(args[:2] == ["docker", "run"] for args in calls)
