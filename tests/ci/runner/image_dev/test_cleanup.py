"""Check cleanup after interrupted and completed runs."""

import json
import os
import signal
import time
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import (
    ci_image_dev,
)

ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


pytestmark = pytest.mark.usefixtures("all_cpus")


def test_only_runs_of_last_week_are_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_image_dev, "TEMP_ROOT", tmp_path)
    for name, days in (("ci-old", 8), ("ci-running", 6), ("ci-cache-1", 9)):
        folder = tmp_path / f"depositarai-{name}"
        folder.mkdir()
        receipt = folder / ("kept" if "cache" in name else "receipt.json")
        receipt.touch()
        long_ago = time.time() - days * 24 * 60 * 60
        for path in (receipt, folder):
            os.utime(path, (long_ago, long_ago))
    link = tmp_path / "depositarai-ci-link"
    link.symlink_to(tmp_path / "depositarai-ci-old")
    ci_image_dev.remove_old_runs()
    left = {path.name for path in tmp_path.iterdir()} - {link.name}
    assert left == {"depositarai-ci-running", "depositarai-ci-cache-1"}


def test_an_interrupted_run_removes_its_containers(tmp_path, monkeypatch):
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\necho "$@" >> "$0.log"\necho lane\n')
    docker.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(ci_image_dev, "STOPPING", Event())
    with pytest.raises(SystemExit) as stopped:
        ci_image_dev.stop_lanes(signal.SIGTERM, None)
    assert stopped.value.code == 143
    find = f"ps --quiet --filter label={ci_image_dev.RUN_LABEL}\n"
    log = docker.with_suffix(".log").read_text()
    assert log == find + "rm --force lane\n"
    paths = (tmp_path, tmp_path, tmp_path)
    with pytest.raises(InterruptedError):
        ci_image_dev.container_command(*paths, "image", "lint", ["true"])


@pytest.mark.parametrize(
    ("status", "requested"), [(0, ""), (1, "lint public-diff")]
)
def test_dev_receipt_preserves_lane_result_when_cleanup_fails(
    checkout, monkeypatch, capsys, request, status, requested
):
    source, base = checkout
    output = source / "output"
    output.mkdir()
    temporary = TemporaryDirectory(dir=output)
    request.addfinalizer(temporary.cleanup)
    cleanup = Mock(side_effect=PermissionError("fixture cleanup failure"))
    monkeypatch.setattr(temporary, "cleanup", cleanup)
    monkeypatch.setattr(ci_image_dev, "TEMP_ROOT", output)
    monkeypatch.setattr(
        ci_image_dev, "TemporaryDirectory", lambda **_options: temporary
    )
    monkeypatch.setattr(ci_image_dev, "dev_image", lambda *_: "image")
    monkeypatch.setattr(ci_image_dev, "locked_packages", lambda *_: output)
    result = "fail" if status else "pass"
    lanes = {"network-probe": {"result": result, "exit_code": status}}

    def run_lanes(_checkout, _packages, _scratch, image, report, _output):
        assert image == "image"
        report["lanes"] = lanes
        return status

    monkeypatch.setattr(ci_image_dev, "run_lanes", run_lanes)
    assert (
        ci_image_dev.run_dev(source, base, "pull_request", requested) == status
    )
    cleanup.assert_called_once_with()
    (receipt,) = output.glob("depositarai-ci-*/receipt.json")
    report = json.loads(receipt.read_text())
    assert report["partial"] is bool(requested)
    assert report.get("selected_lanes", []) == requested.split()
    assert report["result"] == result
    assert report["lanes"] == lanes
    assert report["image_digest"] == "image"
    assert "error" not in report
    assert temporary.name in report["cleanup_error"]
    assert "fixture cleanup failure" in report["cleanup_error"]
    assert temporary.name in capsys.readouterr().err
