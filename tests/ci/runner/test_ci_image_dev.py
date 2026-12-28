"""Check local CI scope and dirty-tree refusal using real Git comparisons."""

import copy
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock

import pytest
import yaml

from depositarai.operations import image_recipes, image_registry
from depositarai.operations.shared.paths import repository_root
from scripts.ci.images import container_inventory, container_scope
from scripts.ci.runner import (
    changed_scope,
    ci_image,
    ci_image_dev,
    ci_image_graph,
    ci_image_scope,
    ci_job,
)

ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


@pytest.fixture(autouse=True)
def all_cpus(monkeypatch):
    """Ignore the CPUs that the person who runs the tests chose."""
    cpus = set(range(os.cpu_count() or 1))
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: cpus)


def git(checkout, *args):
    return ci_image_dev.git(checkout, *args)


def commit(checkout):
    git(checkout, "add", ".")
    git(
        checkout,
        "-c",
        "user.name=CI fixture",
        "-c",
        "user.email=ci@example.test",
        "commit",
        "-qm",
        "fixture",
    )
    return git(checkout, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def image_inputs():
    """The scan reads the product tree, outside the temporary CI checkout."""
    return (
        container_inventory.inventory(),
        image_recipes.reviewed_recipes(),
        frozenset(container_scope.extractor_test_paths()),
    )


@pytest.fixture
def scan_inputs(image_inputs, monkeypatch):
    inventory, recipes, paths = image_inputs
    monkeypatch.setattr(
        container_inventory, "inventory", lambda: copy.deepcopy(inventory)
    )
    monkeypatch.setattr(
        image_recipes, "reviewed_recipes", lambda: copy.deepcopy(recipes)
    )
    monkeypatch.setattr(container_scope, "extractor_test_paths", lambda: paths)


@pytest.fixture
def checkout(tmp_path):
    git(tmp_path, "init", "-q")
    for folder in ("scripts/ci", ci_image_scope.WORKFLOWS):
        skip = shutil.ignore_patterns("__pycache__")
        shutil.copytree(ROOT / folder, tmp_path / folder, ignore=skip)
    return tmp_path, commit(tmp_path)


@pytest.fixture
def startable(checkout):
    """Add the product, which local CI reads from the checkout it tests."""
    root, _ = checkout
    (root / "src").symlink_to(ROOT / "src")
    return root, commit(root)


def test_the_base_is_the_branch_and_not_a_tag(checkout):
    root, base = checkout
    git(root, "update-ref", "refs/remotes/origin/main", base)
    (root / "change").write_text("change\n")
    head = commit(root)
    git(root, "tag", "origin/main", head)
    assert ci_image_dev.clean_revision(root, "")["base"] == base


def test_a_newer_base_counts_from_where_the_branch_left_it(checkout):
    root, base = checkout
    git(root, "switch", "--quiet", "--create", "upstream")
    (root / "newer").write_text("newer\n")
    commit(root)
    git(root, "switch", "--quiet", "--create", "branch", base)
    (root / "change").write_text("change\n")
    commit(root)
    assert ci_image_dev.clean_revision(root, "upstream")["base"] == base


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


@pytest.mark.parametrize(
    ("path", "website", "scans", "extra"),
    [
        ("docs/guide/example.md", False, [], {"docs"}),
        ("web/src/App.tsx", True, ["scan-web"], set()),
        ("dependencies/uv.lock", True, ["scan-conversation-api"], {"docs"}),
    ],
)
@pytest.mark.usefixtures("scan_inputs")
def test_selected_lanes(checkout, monkeypatch, path, website, scans, extra):
    root, base = checkout
    changed = root / path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text("change\n")
    head = commit(root)
    images = [
        {"name": "web", "dockerfile": "web/Dockerfile"},
        {"name": "conversation-api", "dockerfile": "deploy/api/Dockerfile"},
    ]
    recipes = {
        "web": {"inputs": (), "patterns": ("web/src/*",)},
        "conversation-api": {
            "inputs": ("dependencies/uv.lock",),
            "patterns": (),
        },
    }
    for recipe in recipes.values():
        recipe |= {"dockerfile": "Dockerfile", "ignore": ".dockerignore"}
    monkeypatch.setattr(
        ci_image_scope.container_inventory, "inventory", lambda: images
    )
    monkeypatch.setattr(
        ci_image_scope.container_scope.image_recipes,
        "reviewed_recipes",
        lambda: recipes,
    )
    scope = ci_image_scope.scope(root, base, head, "pull_request")
    local, outcomes = ci_image_dev.plan(scope)
    assert (
        local["core-host"]["command"]
        == "bash scripts/ci/runner/run-pytest.sh core-host"
    )
    assert ("website-browser" in local) is website
    assert (outcomes["website-nginx"]["result"] == "hosted") is website
    assert {
        name
        for name, row in outcomes.items()
        if name in {"scan-web", "scan-conversation-api"}
        and row["result"] == "hosted"
    } == set(scans)
    assert local.keys() & {"docs"} == extra
    assert {
        "network-probe",
        "lint",
        "secret-scan",
        "web-static",
        "core-host",
        "core-host-api",
        "core-host-contracts",
        "k3s-install",
        "k3s-offline",
        "observability-offline",
    } <= local.keys()
    assert outcomes["core-api"]["result"] == "hosted"
    assert "core-api" not in local


def test_the_checks_left_to_github_are_printed_with_the_reason(
    capsys, monkeypatch
):
    monkeypatch.delenv("CI_DEV_DOCKER", raising=False)
    advice = "Live PyPI advisory service"
    checks = {
        "lint": {"selected": True, "container": False},
        "core-api": {"selected": True, "container": True},
        "python-audit": {
            "selected": True,
            "container": False,
            "hosted": advice,
        },
        "docs": {"selected": False},
    }
    local, _ = ci_image_dev.plan({"checks": checks})
    assert local.keys() == {"network-probe", "lint"}
    heading, *rows = capsys.readouterr().out.splitlines()
    assert "scripts/ci/jobs.toml" in heading
    assert rows == [
        f"  {ci_image_dev.NEEDS_DOCKER}: core-api",
        f"  {advice}: python-audit",
    ]


@pytest.fixture(scope="module")
def scope_paths():
    tracked = git(ROOT, "ls-files", "-z").split("\0")
    return {
        next(
            path
            for path in tracked
            if changed_scope._matches_scope([path], (pattern,))
        )
        for patterns in changed_scope.PATH_SCOPES.values()
        for pattern in patterns
    }


@pytest.mark.parametrize(
    ("event", "path", "expected"),
    [
        ("pull_request", "README.md", "false"),
        ("pull_request", "docs/guide/new.md", "true"),
        ("push", "README.md", "false"),
        ("push", "docs/guide/new.md", "true"),
        ("push", "scripts/new.sh", "false"),
        ("push", "scripts/ci/install/nested/install-new.sh", "true"),
    ],
)
def test_docs_scope_step(checkout, scope_paths, event, path, expected):
    root, _ = checkout
    for location in scope_paths:
        destination = root / location
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.touch()
    base = commit(root)
    changed = root / path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.touch()
    commit(root)
    (root / "unrelated.md").touch()
    head = commit(root)

    definition = yaml.safe_load(
        (root / ci_image_scope.WORKFLOWS / "ci.yml").read_text()
    )
    steps = definition["jobs"]["docs"]["steps"]
    scope = next(step for step in steps if step.get("id") == "scope")
    output = root / "workflow-output"
    subprocess.run(
        ["bash", "-ec", scope["run"]],
        cwd=root,
        env={
            **os.environ,
            "CI_BASE_SHA": base,
            "CI_HEAD_SHA": head,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_OUTPUT": str(output),
        },
        check=True,
    )
    assert output.read_text() == f"run={expected}\n"


@pytest.mark.usefixtures("scan_inputs")
def test_main_push_skips_full_graph_in_manifest(checkout, monkeypatch):
    monkeypatch.setenv("CI_FULL_MAIN", "false")
    root, base = checkout
    scope = ci_image_scope.scope(root, base, base, "push")
    local, outcomes = ci_image_dev.plan(scope)
    assert outcomes["verify-main-tree"]["result"] == "hosted"
    for name in (
        "lint",
        "core-api",
        "scan",
        "website-browser",
        "python-audit",
        "observability-offline",
        "contribution",
        "docs",
        "duplication",
    ):
        assert outcomes[name]["result"] == "skipped"
    assert set(local) == {"network-probe", "inventory", "chart-config"}


@pytest.mark.usefixtures("scan_inputs")
def test_nightly_selects_full_inventory_without_source_changes(checkout):
    root, base = checkout
    images = ci_image_scope.container_inventory.inventory()
    scope = ci_image_scope.scope(root, base, base, "schedule")
    local, outcomes = ci_image_dev.plan(scope)
    for image in images:
        name = image["name"]
        assert outcomes[f"scan-{name}"]["result"] == "hosted"
        if "dockerfile" in image:
            assert outcomes[f"scan-build-{name}"]["result"] == "hosted"
    assert outcomes["website-nginx"]["result"] == "hosted"
    assert outcomes["python-audit"]["result"] == "hosted"
    assert outcomes["verify-main-tree"]["result"] == "skipped"
    assert {"lint", "core-host", "observability-offline"} <= local.keys()


@pytest.mark.usefixtures("scan_inputs")
def test_divergent_main_push_selects_full_graph(checkout, monkeypatch):
    root, base = checkout
    monkeypatch.setenv("CI_FULL_MAIN", "true")
    local, outcomes = ci_image_dev.plan(
        ci_image_scope.scope(root, base, base, "push")
    )
    assert {"lint", "core-host", "observability-offline"} <= local.keys()
    assert outcomes["verify-main-tree"]["result"] == "hosted"
    assert outcomes["python-audit"]["result"] == "hosted"
    assert outcomes["website-nginx"]["result"] == "hosted"
    for image in ci_image_scope.container_inventory.inventory():
        assert outcomes[f"scan-{image['name']}"]["result"] == "hosted"


@pytest.mark.parametrize("event", ["pull_request", "push"])
@pytest.mark.parametrize(
    "path",
    ["deploy/docker/web-nginx/Dockerfile", "web/package-lock.json"],
)
@pytest.mark.usefixtures("scan_inputs")
def test_ready_and_push_keep_affected_container_lanes(
    checkout, path, event, monkeypatch
):
    monkeypatch.setenv("CI_FULL_MAIN", "false")
    root, base = checkout
    changed = root / path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.touch()
    head = commit(root)
    scope = ci_image_scope.scope(root, base, head, event)
    local, outcomes = ci_image_dev.plan(scope)
    ready = event == "pull_request"
    for name in ("scan-build-web-nginx", "scan-web-nginx"):
        assert outcomes[name]["result"] == "hosted"
    assert ("scan-web" in outcomes) is False
    for name in ("website-nginx", "core-api"):
        assert outcomes[name]["result"] == ("hosted" if ready else "skipped")
        assert name not in local
    assert ("duplication" in local) is ready
    assert outcomes["verify-main-tree"]["result"] == (
        "skipped" if ready else "hosted"
    )


@pytest.mark.parametrize("stage", [False, True])
def test_dev_refuses_dirty_tree_before_docker(startable, monkeypatch, stage):
    root, base = startable
    monkeypatch.setenv("CI_DEV_SLOT_DIR", str(root / ".git" / "ci-slots"))
    if stage:
        with (root / "scripts/ci/runner/changed_scope.py").open(
            "a"
        ) as selector:
            selector.write("\n# uncommitted\n")
        git(root, "add", ".")
    else:
        (root / "untracked").touch()
    result = subprocess.run(
        ["bash", "scripts/ci/runner/ci-image.sh", "dev"],
        cwd=root,
        env={
            **os.environ,
            "CI_DEV_BASE": base,
            "CI_DEV_SLOT_DIR": str(root.parent / "slots"),
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert not (root.parent / "slots").exists()
    assert "Commit your changes and new files" in result.stderr
    assert result.stdout == ""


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


def test_changed_head_after_admission_stops_before_docker(
    startable, monkeypatch
):
    root, base = startable
    (root / "new").touch()
    commit(root)
    monkeypatch.setattr(ci_image_dev, "dev_image", pytest.fail)
    with pytest.raises(ValueError, match="commit changed"):
        ci_image_dev.run_dev(
            root, base, "pull_request", "lint", expected_commit=base
        )


@pytest.mark.usefixtures("scan_inputs")
def test_named_run_lists_platform_checks_separately_from_uploads(
    checkout, capsys
):
    root, base = checkout
    selection = ci_image_scope.scope(root, base, base, "pull_request")
    ci_image_dev.plan(selection, ["lint"])
    output = capsys.readouterr().out
    assert "Dependency Review" in output
    assert "ready pull request" in output
    assert "upload-sarif" not in output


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


@pytest.mark.usefixtures("scan_inputs")
def test_an_image_check_without_a_changed_image_is_refused(checkout):
    root, base = checkout
    (root / "README.md").write_text("change\n")
    selection = ci_image_scope.scope(root, base, commit(root), "pull_request")
    for lane in ("scan-build", "scan-extractor"):
        with pytest.raises(ValueError, match="set CI_DEV_BASE=COMMIT"):
            ci_image_dev.plan(selection, [lane])
    _, results = ci_image_dev.plan(selection)
    assert "change no such image" in results["scan-build"]["reason"]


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


RECIPE = "a" * 64
LOCAL_TAG = f"depositarai-ci:{RECIPE}"
SIGNED = "sha256:" + "b" * 64
GH_VERSION = re.search(
    r"(?m)^gh_version=(.+)$", (ROOT / ci_image.TOOLS).read_text()
)[1]


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """Stand in for Docker, the installer and the lookup of a signature."""
    images, commands = {}, []

    def run(command, *, check, **_options):
        assert check
        commands.append(command)
        if command[:2] == ["docker", "tag"]:
            images[command[-1]] = "pulled image"
        elif command[0] == "bash":
            assert command[1:3] == [
                str(ROOT / "scripts/ci/install/install-tool.sh"),
                "gh",
            ]
            Path(command[-1], "gh").touch()

    def published(*image):
        assert image == ("ci", RECIPE)
        program = tmp_path / f"cache/gh-{GH_VERSION}/gh"
        assert os.environ["PATH"].startswith(f"{program.parent}:")
        assert program.exists()
        return SIGNED

    stand_in = Mock(published=Mock(side_effect=published))
    stand_in.RegistryError = image_registry.RegistryError
    monkeypatch.setattr(ci_image_dev, "image_registry", stand_in)
    monkeypatch.setattr(ci_image_dev.subprocess, "run", run)
    monkeypatch.setattr(ci_image_dev, "image_id", images.get)
    monkeypatch.setattr(ci_image, "image_id", images.get)
    monkeypatch.setattr(ci_image_dev, "build", lambda tag: f"built {tag}")
    monkeypatch.setenv("CI_IMAGE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", os.environ["PATH"])
    return images, commands, stand_in.published


def test_an_image_on_this_machine_needs_no_check(machine):
    images, commands, published = machine
    images[LOCAL_TAG] = "local image"
    assert ci_image_dev.dev_image(LOCAL_TAG) == "local image"
    published.assert_not_called()
    assert commands == []


def test_a_missing_image_is_pulled_by_its_signed_digest(machine, capsys):
    images, commands, published = machine
    # An image under the name of the registry has not been checked.
    reference = f"{ci_image_dev.CI_REGISTRY}@{SIGNED}"
    images[f"{ci_image_dev.CI_REGISTRY}:{RECIPE}"] = "unchecked image"
    assert ci_image_dev.dev_image(LOCAL_TAG) == "pulled image"
    install, *docker = commands
    assert install[0] == "bash"
    assert docker == [
        ["docker", "pull", "--platform", "linux/amd64", reference],
        ["docker", "tag", reference, LOCAL_TAG],
    ]
    assert "Building" not in capsys.readouterr().err
    # The next image needs no second installation of gh.
    images.clear()
    ci_image_dev.dev_image(LOCAL_TAG)
    assert commands[3:] == docker


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ([None], "main has signed none for this recipe"),
        (image_registry.RegistryError(503, "busy"), "ghcr.io answered 503"),
        (TimeoutError("timed out"), "timed out"),
        (subprocess.CalledProcessError(1, ["gh"]), "exit status 1"),
        (ValueError("other content"), "other content"),
    ],
    ids=str,
)
def test_an_image_without_a_checked_signature_is_built_here(
    machine, capsys, answer, reason
):
    _, commands, published = machine
    published.side_effect = answer
    assert ci_image_dev.dev_image(LOCAL_TAG) == f"built {LOCAL_TAG}"
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("Building the CI image here: ")
    assert reason in line
    assert not any(command[0] == "docker" for command in commands)


def test_a_refused_cache_stops_before_a_build(machine, tmp_path):
    _, commands, published = machine
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache").chmod(0o770)
    with pytest.raises(ValueError, match="CI cache"):
        ci_image_dev.dev_image(LOCAL_TAG)
    published.assert_not_called()
    assert commands == []


def test_a_failed_installation_of_gh_leaves_nothing(machine, monkeypatch):
    _, _, published = machine
    working = ci_image_dev.subprocess.run

    def fail(command, **options):
        working(command, **options)
        raise subprocess.CalledProcessError(1, command)

    with monkeypatch.context() as patch:
        patch.setattr(ci_image_dev.subprocess, "run", fail)
        assert ci_image_dev.dev_image(LOCAL_TAG) == f"built {LOCAL_TAG}"
    assert not list(ci_image.cache_dir().glob("gh-*/*"))
    published.assert_not_called()
    assert ci_image_dev.dev_image(LOCAL_TAG) == "pulled image"


@pytest.fixture
def start(monkeypatch):
    """Call the entry point with a stand-in for the run."""
    monkeypatch.setattr(ci_image_dev, "git", lambda *_: str(ROOT))
    monkeypatch.setattr(ci_image_dev, "stop_on_signals", lambda: None)
    monkeypatch.setattr(ci_image_dev, "run_dev", Mock(return_value=0))

    def main(*options, **variables):
        for name in ("CI_DEV_BASE", "CI_DEV_EVENT", "LANES"):
            monkeypatch.delenv(name, raising=False)
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(sys, "argv", ["ci_image_dev.py", *options])
        return ci_image_dev.main()

    return main


def test_ci_dev_reports_a_pull_timeout(start, capsys):
    ci_image_dev.run_dev.side_effect = subprocess.TimeoutExpired(
        ["docker", "pull"], ci_image_dev.PULL_TIMEOUT
    )
    assert start() == 1
    assert "timed out" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("options", "variables", "comparison"),
    [
        ((), {}, ("", "pull_request")),
        ((), {"CI_DEV_BASE": "a", "CI_DEV_EVENT": "push"}, ("a", "push")),
        (("--base", "b", "--event", "push"), {}, ("b", "push")),
        ((), {"CI_DEV_EVENT": "schedule"}, ("", "schedule")),
        (("--base", "b"), {"CI_DEV_BASE": "a"}, ("b", "pull_request")),
    ],
)
def test_ci_dev_compares_what_was_asked_for(
    start, options, variables, comparison
):
    assert start(*options, **variables) == 0
    ci_image_dev.run_dev.assert_called_once_with(
        ROOT, *comparison, "", expected_commit=""
    )


@pytest.mark.parametrize(
    ("options", "variables", "message"),
    [
        (("--event", "pull"), {}, "the event must be one of"),
        ((), {"CI_DEV_EVENT": "pull"}, "the event must be one of"),
        (("--lanes", "lint"), {}, "unrecognized arguments"),
        (("lint",), {}, "unrecognized arguments"),
    ],
)
def test_ci_dev_refuses_an_unknown_input(
    start, capsys, options, variables, message
):
    with pytest.raises(SystemExit) as stopped:
        start(*options, **variables)
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err
    ci_image_dev.run_dev.assert_not_called()
