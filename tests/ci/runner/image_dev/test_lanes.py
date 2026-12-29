"""Validate requested lanes and their dependencies before admission."""

import fcntl
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import (
    ci_image_dev,
    ci_image_graph,
    ci_job,
)

ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


pytestmark = pytest.mark.usefixtures("all_cpus")


@pytest.mark.parametrize(
    ("lanes", "message"),
    [
        ("lint bogus", "unknown lane 'bogus'"),
        ("core-api", "'core-api': needs Docker; set CI_DEV_DOCKER=1"),
        ("release-select", "hosted-only lane 'release-select'"),
        (
            "lint $(touch evaluated) `touch evaluated`; &",
            "unknown lane '$(touch'",
        ),
    ],
)
def test_bad_lanes_fail_before_docker(startable, lanes, message):
    root, base = startable
    git_dir = root / ".git"
    bin_dir = git_dir / "bin"
    bin_dir.mkdir()
    path = f"{bin_dir}:{Path(sys.executable).parent}"
    docker = bin_dir / "docker"
    docker.write_text("#!/bin/sh\ntouch .git/docker-called\nexit 1\n")
    docker.chmod(0o700)
    if lanes == "lint bogus":
        # Stand in for a host whose python3 predates the TOML reader.
        (bin_dir / "python3").write_text("#!/bin/sh\nexit 1\n")
        newer = bin_dir / "python3.14"
        newer.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        for executable in (bin_dir / "python3", newer):
            executable.chmod(0o700)
    result = subprocess.run(
        ["bash", "scripts/ci/runner/ci-image.sh", "dev"],
        cwd=root,
        env={
            **os.environ,
            "PATH": f"{path}:{os.environ['PATH']}",
            "LANES": lanes,
            "CI_DEV_BASE": base,
            "CI_DEV_SLOT_DIR": str(git_dir / "ci-slots"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert not (git_dir / "ci-slots").exists()
    assert not (git_dir / "docker-called").exists()
    assert not (root / "evaluated").exists()
    assert result.returncode == 2
    assert message in result.stderr
    names = result.stderr.split("Locally runnable lanes: ")[1].splitlines()[0]
    jobs = ci_job.manifest(root)
    assert set(names.split()) == {
        name
        for name, row in jobs.items()
        if not row["container"] and "hosted" not in row
    }


def test_invalid_lane_never_joins_a_busy_queue(startable):
    root, base = startable
    slots = root / ".git/slots"
    slots.mkdir(mode=0o700)
    with (slots / "1.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = subprocess.run(
            ["bash", "scripts/ci/runner/ci-image.sh", "dev"],
            cwd=root,
            env={
                **os.environ,
                "CI_DEV_BASE": base,
                "CI_DEV_SLOT_DIR": str(slots),
                "CI_DEV_SLOTS": "1",
                "LANES": "linnt",
            },
            capture_output=True,
            text=True,
            timeout=15,
        )
    assert result.returncode == 2
    assert "Locally runnable lanes:" in result.stderr
    assert "waited" not in result.stderr


def test_requested_lanes_run_once_and_cannot_disappear():
    names = ci_image_dev.requested_lanes(ROOT, " lint  public-diff lint ")
    assert names == ["lint", "public-diff"]
    checks = {"lint": {"container": False}}
    with pytest.raises(ValueError, match="public-diff"):
        ci_image_dev.plan({"checks": checks}, names)


def test_a_requested_lane_brings_the_lanes_it_needs():
    checks = {"tests": {}, "report": {"needs": ["tests"]}}
    local, _ = ci_image_dev.plan({"checks": checks}, ["report"])
    assert local.keys() == {"network-probe", "report", "tests"}
    del checks["tests"]
    with pytest.raises(
        ValueError, match="no check in this commit for 'tests'"
    ):
        ci_image_dev.plan({"checks": checks}, ["report"])


def test_a_cycle_reaches_the_scheduler_without_repeating_the_walk():
    # Stop a broken walk on its second trip around the cycle.
    needs = Mock()
    needs.__iter__ = Mock(
        side_effect=[iter(["report"]), AssertionError("repeated dependency")]
    )
    checks = {"report": {"needs": ["tests"]}, "tests": {"needs": needs}}
    local, _ = ci_image_dev.plan({"checks": checks}, ["report"])
    assert local.keys() == {"network-probe", "report", "tests"}
    local["tests"]["needs"] = ["report"]
    graph = ci_image_dev.lane_graph(ROOT, local)
    with pytest.raises(ValueError, match="cycle"):
        ci_image_graph.run_graph(graph, pytest.fail, pytest.fail)


def test_a_lane_without_a_measurement_follows_a_short_measured_lane(tmp_path):
    durations = tmp_path / ci_image_dev.LANE_DURATIONS
    durations.parent.mkdir(parents=True, exist_ok=True)
    durations.write_text('{"short": 0.5}')
    graph = ci_image_dev.lane_graph(tmp_path, {"unknown": {}, "short": {}})
    assert list(graph) == ["short", "unknown"]
