"""Check container arguments, scheduling and lane receipts."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import (
    ci_image,
    ci_image_dev,
    ci_image_graph,
    ci_job,
)

ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


pytestmark = pytest.mark.usefixtures("all_cpus")


def test_observability_lane_runs_shared_suite_with_frozen_assets():
    jobs = ci_job.manifest(ROOT)
    command = ci_image_dev.lane_command(
        "observability-offline", jobs["observability-offline"]
    )
    assert command == [
        "bash",
        "scripts/ci/ci.sh",
        "--local",
        "observability-offline",
    ]


def test_core_host_lane_uses_local_scratch(checkout):
    root, _ = checkout
    jobs = ci_job.manifest(root)
    command = ci_image_dev.lane_command("core-host", jobs["core-host"])
    assert command == ["bash", "scripts/ci/ci.sh", "--local", "core-host"]
    scratch = root / "scratch"
    scratch.mkdir()
    report = {"base": "", "commit": "", "event": "schedule"}
    args = ci_image_dev.container_command(
        *(root, root / "env", scratch, "image", "core-host", command),
        temporary=scratch,
        extra_env=ci_image_dev.check_environment(report),
    )
    assert f"--cgroup-parent={ci_image.CI_SLICE}" in args
    assert args[args.index("--label") + 1] == ci_image_dev.RUN_LABEL
    assert f"type=bind,src={scratch},dst=/tmp" in args
    assert args[args.index("--network") + 1] == "none"
    # The variables that GitHub sets for every step. Tests detect a hosted run
    # by GITHUB_ACTIONS.
    values = dict(item.split("=", 1) for item in args if "=" in item)
    assert values["GITHUB_EVENT_NAME"] == "schedule"
    names = ("CI", "GITHUB_ACTIONS", "GITHUB_WORKSPACE", "RUNNER_TEMP", "HOME")
    expected = ["true", None, str(root), str(scratch), ci_image_dev.CI_HOME]
    assert [values.get(name) for name in names] == expected


@pytest.mark.parametrize("requested", [[], ["lint", "public-diff"]])
def test_dev_dispatch_preserves_container_and_slot_settings(
    tmp_path, monkeypatch, requested
):
    jobs = ci_job.manifest(ROOT)
    selection = {
        "checks": {
            name: {**jobs[name], "selected": name != "public-diff"}
            for name in ("lint", "public-diff", "secret-scan")
        },
        "accounts": {"passwd": "", "group": ""},
        "cpu_affinity": CPUS,
    }
    monkeypatch.setattr(ci_image_dev, "select", lambda *_: selection)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    slot = Mock(wraps=ci_image_dev.worker_slots)
    monkeypatch.setattr(ci_image_dev, "subprocess", Mock(run=run))
    monkeypatch.setattr(ci_image_dev, "worker_slots", slot)
    report = dict.fromkeys(("base", "commit", "tree", "event"), "fixture")
    report["selected_lanes"] = requested
    assert (
        ci_image_dev.run_lanes(
            ROOT, tmp_path, tmp_path, "image-id", report, tmp_path
        )
        == 0
    )
    expected = set(requested or ["lint", "secret-scan"])
    commands = [call.args[0] for call in run.call_args_list]
    assert commands[0][-1] == ci_image.NETWORK_PROBE_TARGET
    assert {argv[-1] for argv in commands[1:]} == expected
    assert slot.call_count == len(commands) == len(expected) + 1
    for argv in commands:
        assert f"--cgroup-parent={ci_image.CI_SLICE}" in argv
        assert argv[argv.index("image-id") + 1 :][:3] == ["nice", "-n", "19"]
    for argv in commands[1:]:
        assert argv[-4:-1] == ["bash", "scripts/ci/ci.sh", "--local"]


def test_local_failure_tails_follow_all_results(tmp_path, monkeypatch, capsys):
    names = ("lint", "public-diff", "secret-scan")
    checks = {name: {"selected": True, "container": False} for name in names}
    selection = {"checks": checks, "accounts": {}, "cpu_affinity": CPUS}
    monkeypatch.setattr(ci_image_dev, "select", lambda *_: selection)
    monkeypatch.setattr(ci_image_dev, "container_command", lambda *a, **kw: a)

    def run(args, stdout, **_options):
        name = args[4]
        print(f"\033[32mreason {name}\033[0m\nCI_TEST_PROOF", file=stdout)
        return subprocess.CompletedProcess(args, int(name in names))

    monkeypatch.setattr(ci_image_dev.subprocess, "run", run)
    report = dict.fromkeys(("base", "commit", "tree", "event"), "fixture")
    paths = (ROOT, tmp_path, tmp_path, "image", report, tmp_path)
    assert ci_image_dev.run_lanes(*paths) == 1
    output = capsys.readouterr().out
    assert output.count("reason lint") == 1
    assert "CI_TEST_" not in output and "\033" not in output
    for name in names:
        assert output.index(f"{name}.log") < output.index("reason lint")
        assert f'make ci-dev LANES="{name}"' in output
    assert "reason public-diff" not in output
    assert "reason secret-scan" not in output


def test_ready_lanes_start_by_duration_and_manifest_order(
    tmp_path, monkeypatch
):
    timings = tmp_path / ci_image_dev.LANE_DURATIONS
    timings.parent.mkdir(parents=True)
    timings.write_text(
        json.dumps(
            {
                "python-coverage": 0,
                "long": 5,
                "a-tie": 3,
                "z-tie": 3,
                "short": 1,
            }
        )
    )
    needs = {ci_image_dev.COVERAGE_LANE: ["long", "short"]}
    checks = {
        name: {
            "selected": True,
            "container": False,
            "needs": needs.get(name, []),
        }
        for name in (
            "z-unmeasured",
            "short",
            "z-tie",
            ci_image_dev.COVERAGE_LANE,
            "a-tie",
            "long",
            "a-unmeasured",
        )
    }
    selection = {
        "checks": checks,
        "accounts": {},
        "cpu_affinity": CPUS,
    }
    monkeypatch.setattr(ci_image_dev, "select", lambda *_: selection)
    monkeypatch.setattr(ci_image_dev, "check_account_mounts", lambda *_: [])
    monkeypatch.setattr(ci_image_graph, "MAX_LANES", 1)

    def command(_checkout, _env, _scratch, _image, name, _argv, **_options):
        return [name]

    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(ci_image_dev, "container_command", command)
    monkeypatch.setattr(ci_image_dev.subprocess, "run", run)
    report = {
        "base": "a" * 40,
        "commit": "b" * 40,
        "tree": "c" * 40,
        "event": "pull_request",
    }
    assert (
        ci_image_dev.run_lanes(
            tmp_path, tmp_path, tmp_path / "scratch", "image", report, tmp_path
        )
        == 0
    )
    assert [call.args[0][0] for call in run.call_args_list] == [
        "network-probe",
        "long",
        "short",
        ci_image_dev.COVERAGE_LANE,
        "z-tie",
        "a-tie",
        "z-unmeasured",
        "a-unmeasured",
    ]


@pytest.mark.parametrize(
    "failed_lane", [None, "python-coverage", "k3s-offline"]
)
def test_local_gate_receipt_waits_for_measured_lanes(
    tmp_path, monkeypatch, capsys, failed_lane
):
    coverage = "python-coverage"
    jobs = ci_job.manifest(ROOT)
    producers = jobs[coverage]["needs"]
    assert set(producers) == {
        "core-host",
        "core-host-api",
        "core-host-contracts",
        "k3s-install",
        "k3s-offline",
    }
    selected = {
        name: {**jobs[name], "selected": True}
        for name in [coverage, *producers]
    }
    selection = {
        "checks": selected,
        "accounts": {},
        "cpu_affinity": CPUS,
    }
    monkeypatch.setattr(ci_image_dev, "select", lambda *_: selection)
    monkeypatch.setattr(ci_image_dev, "check_account_mounts", lambda *_: [])
    revision = {"base": "a" * 40, "commit": "b" * 40, "tree": "c" * 40}
    report = {**revision, "event": "pull_request"}
    calls = []
    scratch = tmp_path / "scratch"
    directory = tmp_path / "output"
    directory.mkdir()

    def command(_checkout, _env, scratch, _image, name, argv, **options):
        env = options["extra_env"]
        assert env["BASE_SHA"] == revision["base"]
        if name in producers:
            assert env["CI_WORKER_BUDGET"] == str(scratch / "workers")
        else:
            assert "CI_WORKER_BUDGET" not in env
        if name in producers:
            file = Path(env["COVERAGE_FILE"])
            assert (
                file == scratch / "python-coverage-local" / name / "coverage"
            )
            assert file.with_name("source").read_text().splitlines() == [
                revision["commit"],
                revision["tree"],
            ]
            file.with_suffix(".test").touch()
        if name == coverage:
            paths = map(Path, env["CI_COVERAGE_SHARDS"].splitlines())
            assert {
                path.name
                for path in paths
                if (path / "coverage.test").is_file()
            } == set(producers)
            assert argv == ["bash", "scripts/ci/ci.sh", "--local", coverage]
        calls.append(name)
        return [name]

    def run(argv, **_options):
        return subprocess.CompletedProcess(argv, int(argv[0] == failed_lane))

    monkeypatch.setattr(ci_image_dev, "container_command", command)
    monkeypatch.setattr(ci_image_dev.subprocess, "run", run)
    assert ci_image_dev.run_lanes(
        ROOT, tmp_path, scratch, "image", report, directory
    ) == int(failed_lane is not None)
    receipt = json.loads((directory / "receipt.json").read_text())
    assert receipt["cpu_affinity"] == CPUS
    log = f"\n  {directory / str(failed_lane)}.log\n"
    assert (log in capsys.readouterr().out) == (failed_lane is not None)
    slots = {path.name for path in (scratch / "workers").iterdir()}
    assert slots == set(map(str, range(len(CPUS))))
    lane = receipt["lanes"][coverage]
    if failed_lane in producers:
        assert receipt["lanes"][failed_lane]["result"] == "fail"
        assert coverage not in calls
        assert lane["result"] == "skipped"
        assert lane["reason"] == f"{failed_lane} did not pass"
        return
    assert calls[-1] == coverage
    status = int(failed_lane == coverage)
    assert lane["result"] == ("fail" if status else "pass")
    assert lane["exit_code"] == status
    assert lane["log"] == f"{coverage}.log"
