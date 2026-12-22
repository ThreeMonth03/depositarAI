"""Check local CI scope and dirty-tree refusal using real Git comparisons."""

import json
import os
import shutil
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pytest
import yaml

from scripts.ci import (
    ci_image,
    ci_image_dev,
    ci_image_graph,
    ci_image_receipt,
    ci_image_scope,
    ci_job,
)
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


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


@pytest.fixture
def checkout(tmp_path):
    git(tmp_path, "init", "-q")
    files = [
        ROOT / "scripts/ci/changed-scope.py",
        ROOT / ci_job.MANIFEST,
        *(ROOT / ci_image_scope.WORKFLOWS).glob("*.yml"),
    ]
    for source in files:
        destination = tmp_path / source.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    return tmp_path, commit(tmp_path)


@pytest.mark.parametrize(
    ("path", "website", "scans", "extra"),
    [
        ("docs/guide/example.md", False, [], {"docs"}),
        ("web/src/App.tsx", True, ["scan-web"], set()),
        (
            "tests/integration/public_entry/test_product_health_alerts.py",
            True,
            [],
            {
                "observability-lint",
                "observability-chart",
                "observability-offline",
            },
        ),
        (
            "dependencies/uv.lock",
            True,
            ["scan-conversation-api"],
            {
                "docs",
                "observability-offline",
                "observability-chart",
                "observability-lint",
            },
        ),
    ],
)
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
        "web": {"patterns": ("web/src/*",)},
        "conversation-api": {"inputs": ("dependencies/uv.lock",)},
    }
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
    assert local["core-unit"]["command"] == "make test"
    browser = outcomes["private-website-browser"]
    assert (browser["result"] == "hosted") is website
    assert {
        name
        for name, row in outcomes.items()
        if name in {"scan-web", "scan-conversation-api"}
        and row["result"] == "hosted"
    } == set(scans)
    filtered = {
        "docs",
        "observability-offline",
        "observability-chart",
        "observability-lint",
    }
    assert local.keys() & filtered == extra
    assert {
        "network-probe",
        "core-source",
        "lint",
        "web-static",
        "core-unit",
        "geo-maintenance",
        "core-host-tests",
        "core-host-contracts",
        "core-host-runtime",
        "search-tests",
    } <= local.keys()
    assert outcomes["core-host-runtime-docker"]["result"] == "hosted"
    for stage in ("api-images", "core-api"):
        assert outcomes[stage]["result"] == "hosted"
        assert stage not in local


@pytest.fixture(scope="module")
def scope_paths():
    selector = run_path(str(ROOT / "scripts/ci/changed-scope.py"))
    tracked = git(ROOT, "ls-files", "-z").split("\0")
    return {
        next(
            path
            for path in tracked
            if selector["_matches_scope"]([path], (pattern,))
        )
        for patterns in selector["PATH_SCOPES"].values()
        for pattern in patterns
    }


@pytest.mark.parametrize(
    ("workflow", "event", "path", "expected"),
    [
        ("docs", "pull_request", "README.md", "false"),
        ("docs", "pull_request", "docs/guide/new.md", "true"),
        ("docs", "push", "README.md", "false"),
        ("docs", "push", "docs/guide/new.md", "true"),
        ("docs", "push", "scripts/ci/nested/install-new.sh", "false"),
        ("docs", "push", "scripts/ci/install-new.sh", "true"),
        ("observability-offline", "pull_request", "README.md", "false"),
        (
            "observability-offline",
            "pull_request",
            "search/http/new.py",
            "true",
        ),
        ("observability-offline", "workflow_dispatch", "README.md", "true"),
    ],
)
def test_workflow_scope_step(
    checkout, scope_paths, workflow, event, path, expected
):
    job = "build" if workflow == "docs" else workflow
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
        (root / ci_image_scope.WORKFLOWS / f"{workflow}.yml").read_text()
    )
    steps = definition["jobs"][job]["steps"]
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
        "private-website-browser",
        "python-audit",
        "observability-offline",
        "contribution",
        "inventory-sarif",
    ):
        assert outcomes[name]["result"] == "skipped"
    images = {"inventory", "chart-config", "chart-config-gate"}
    assert set(local) == {"network-probe", "duplication", *images}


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
    assert outcomes["private-website-browser"]["result"] == "hosted"
    assert outcomes["python-audit"]["result"] == "hosted"
    assert outcomes["verify-main-tree"]["result"] == "skipped"
    assert {"lint", "core-unit", "observability-offline"} <= local.keys()


def test_divergent_main_push_selects_full_graph(checkout, monkeypatch):
    root, base = checkout
    monkeypatch.setenv("CI_FULL_MAIN", "true")
    local, outcomes = ci_image_dev.plan(
        ci_image_scope.scope(root, base, base, "push")
    )
    assert {"lint", "core-unit", "observability-offline"} <= local.keys()
    assert outcomes["verify-main-tree"]["result"] == "hosted"
    assert outcomes["python-audit"]["result"] == "hosted"
    assert outcomes["private-website-browser"]["result"] == "hosted"
    for image in ci_image_scope.container_inventory.inventory():
        assert outcomes[f"scan-{image['name']}"]["result"] == "hosted"


@pytest.mark.parametrize("event", ["pull_request", "push"])
@pytest.mark.parametrize(
    "path",
    ["deploy/docker/web-nginx/Dockerfile", "web/package-lock.json"],
)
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
    for name in ("private-website-browser", "core-api"):
        assert outcomes[name]["result"] == ("hosted" if ready else "skipped")
        assert name not in local
    assert ("inventory-sarif" in local) is ready
    assert outcomes["verify-main-tree"]["result"] == (
        "skipped" if ready else "hosted"
    )


@pytest.mark.parametrize("stage", [False, True])
def test_dev_refuses_dirty_tree_before_docker(checkout, monkeypatch, stage):
    root, base = checkout
    monkeypatch.setenv("CI_DEV_SLOT_DIR", str(root / ".git" / "ci-slots"))
    if stage:
        with (root / "scripts/ci/changed-scope.py").open("a") as selector:
            selector.write("\n# uncommitted\n")
        git(root, "add", ".")
    else:
        (root / "untracked").touch()
    result = subprocess.run(
        [str(ROOT / "scripts/ci/ci-image.sh"), "dev", "--base", base],
        cwd=root,
        env={**os.environ, "CI_DEV_SLOT_DIR": str(root.parent / "slots")},
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert "requires a clean worktree" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("lanes", "message"),
    [
        ("lint bogus", "unknown lane 'bogus'"),
        ("api-images", "hosted-only lane 'api-images'"),
        ("validate", "hosted-only lane 'validate'"),
        ("python-coverage", "lane 'python-coverage' requires: core-"),
        (
            "lint $(shell touch make-evaluated) `touch shell-evaluated`; &",
            "unknown lane '$(shell'",
        ),
    ],
)
def test_make_rejects_bad_lanes_before_docker(checkout, lanes, message):
    root, base = checkout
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
        ["make", "-f", str(ROOT / "Makefile"), "ci-dev", f"LANES={lanes}"],
        cwd=root,
        env={
            **os.environ,
            "PATH": f"{path}:{os.environ['PATH']}",
            "CI_DEV_BASE": base,
            "CI_DEV_SLOT_DIR": str(git_dir / "ci-slots"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert not (git_dir / "docker-called").exists()
    assert not (root / "make-evaluated").exists()
    assert not (root / "shell-evaluated").exists()
    assert result.returncode == 2
    assert "Error 2" in result.stderr
    assert message in result.stderr
    names = result.stderr.split("Locally runnable lanes: ")[1].splitlines()[0]
    jobs = ci_job.manifest(root)
    assert set(names.split()) == {
        name
        for name, row in jobs.items()
        if not row["container"] and "hosted" not in row
    }


def test_requested_lanes_run_once_and_cannot_disappear():
    names = ci_image_dev.requested_lanes(ROOT, " lint  public-diff lint ")
    assert names == ["lint", "public-diff"]
    checks = {"lint": {"container": False}}
    with pytest.raises(KeyError, match="public-diff"):
        ci_image_dev.plan({"checks": checks}, names)


@pytest.mark.parametrize("allow_failures", [False, True])
def test_partial_receipt_is_refused_as_full_evidence(allow_failures):
    lanes = {"lint": {"result": "pass"}}
    report = {"tree": "tree", "lanes": lanes, "result": "pass"}
    ci_image_receipt.validate_receipt(report, tree="tree")
    ci_image_receipt.validate_receipt(
        {**report, "partial": False}, tree="tree"
    )
    with pytest.raises(ValueError, match="partial receipt"):
        ci_image_receipt.validate_receipt(
            {**report, "partial": True},
            tree="tree",
            allow_failures=allow_failures,
        )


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
    digest = "sha256:" + "b" * 64
    monkeypatch.setattr(
        ci_image_dev, "dev_image", lambda *_: ("image", digest)
    )
    monkeypatch.setattr(ci_image_dev, "cache_dir", lambda: output)
    monkeypatch.setattr(
        ci_image_dev,
        "provisioned_environment",
        lambda *_args, **_options: nullcontext(output),
    )
    monkeypatch.setattr(ci_image_dev.ci_cache, "evict", lambda *_: None)
    monkeypatch.setattr(ci_image_dev, "LOCKS", ())
    monkeypatch.setattr(ci_image_dev, "environment_key", lambda *_: "key")
    result = "fail" if status else "pass"
    lanes = {"network-probe": {"result": result, "exit_code": status}}

    def run_lanes(_checkout, _environment, _scratch, image, report, _output):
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
    assert report["image_digest"] == digest
    assert report["image_digest_source"] == "registry"
    assert "error" not in report
    assert temporary.name in report["cleanup_error"]
    assert "fixture cleanup failure" in report["cleanup_error"]
    assert temporary.name in capsys.readouterr().err


def test_observability_lane_runs_shared_suite_with_frozen_assets():
    jobs = ci_job.manifest(ROOT)
    command = ci_image_dev.lane_command(
        ROOT, "observability-offline", jobs["observability-offline"]
    )
    assert command == [
        "bash",
        "scripts/ci/ci.sh",
        "--local",
        "observability-offline",
    ]


def test_core_unit_lane_uses_make_with_local_scratch(checkout):
    root, _ = checkout
    jobs = ci_job.manifest(root)
    command = ci_image_dev.lane_command(root, "core-unit", jobs["core-unit"])
    assert command == ["bash", "scripts/ci/ci.sh", "--local", "core-unit"]
    assert not ci_image.container_lane("core-unit")
    scratch = root / "scratch"
    scratch.mkdir()
    args = ci_image_dev.container_command(
        root, root / "env", scratch, "image", "core-unit", command
    )
    assert f"--cgroup-parent={ci_image.CI_SLICE}" in args
    assert "--cpuset-cpus" not in args
    assert f"type=bind,src={scratch / 'core-unit-tmp'},dst=/tmp" in args


@pytest.mark.parametrize("requested", [[], ["lint", "public-diff"]])
def test_dev_dispatch_preserves_container_and_slot_settings(
    tmp_path, monkeypatch, requested
):
    jobs = ci_job.manifest(ROOT)
    selection = {
        "checks": {
            name: {**jobs[name], "selected": name != "public-diff"}
            for name in ("lint", "public-diff", "core-source")
        },
        "accounts": {"passwd": "", "group": ""},
        "cpu_affinity": CPUS,
    }
    monkeypatch.setattr(ci_image_dev, "select", lambda *_: selection)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    slot = Mock(wraps=ci_image_dev.worker_slot)
    monkeypatch.setattr(ci_image_dev, "subprocess", Mock(run=run))
    monkeypatch.setattr(ci_image_dev, "worker_slot", slot)
    report = dict.fromkeys(("base", "commit", "tree", "event"), "fixture")
    report["selected_lanes"] = requested
    assert (
        ci_image_dev.run_lanes(
            ROOT, tmp_path, tmp_path, "image-id", report, tmp_path
        )
        == 0
    )
    expected = set(requested or ["lint", "core-source"])
    commands = [call.args[0] for call in run.call_args_list]
    assert commands[0][-1] == ci_image.NETWORK_PROBE_TARGET
    assert {argv[-1] for argv in commands[1:]} == expected
    assert slot.call_count == len(commands) == len(expected) + 1
    for argv in commands:
        assert f"--cgroup-parent={ci_image.CI_SLICE}" in argv
        assert argv[argv.index("image-id") + 1 :][:3] == ["nice", "-n", "19"]
    for argv in commands[1:]:
        assert argv[-4:-1] == ["bash", "scripts/ci/ci.sh", "--local"]


def test_hosted_receipt_includes_failed_and_unreached_checks(tmp_path):
    jobs = ci_job.manifest(ROOT)
    results = ci_image_receipt.job_results(
        jobs,
        "ci",
        "lint",
        {
            "lint": {"outcome": "success"},
            "embedded-programs": {"outcome": "failure"},
        },
        tmp_path,
    )
    assert {name: lane["result"] for name, lane in results.items()} == {
        "lint": "pass",
        "embedded-programs": "fail",
        "python-types": "skipped",
    }
    assert all("invocation" not in lane for lane in results.values())


@pytest.mark.parametrize(
    ("event", "pr_outcome", "source_outcome", "passed"),
    [
        ("push", "skipped", "success", True),
        ("workflow_dispatch", "skipped", "success", True),
        ("pull_request", "success", "success", True),
        ("pull_request", "skipped", "success", False),
        ("push", "skipped", "failure", False),
    ],
)
def test_source_receipt_accounts_for_pr_only_checks(
    tmp_path, event, pr_outcome, source_outcome, passed
):
    jobs = ci_job.manifest(ROOT)
    steps = {
        "catalog-summary": {"outcome": pr_outcome},
        "catalog-recipe": {"outcome": pr_outcome},
        "public-diff": {"outcome": pr_outcome},
        "core-source": {"outcome": source_outcome},
    }
    lanes = ci_image_receipt.job_results(
        jobs, "ci", "core-source", steps, tmp_path
    )
    assert lanes.keys() == steps.keys()
    assert ci_image_receipt.job_passed(jobs, lanes, event) is passed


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
        "skipped_images": [],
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
    "failed_lane", [None, "python-coverage", "core-host-runtime"]
)
def test_local_gate_receipt_waits_for_measured_lanes(
    tmp_path, monkeypatch, failed_lane
):
    coverage = "python-coverage"
    jobs = ci_job.manifest(ROOT)
    producers = jobs[coverage]["needs"]
    assert set(producers) == {
        "core-unit",
        "geo-maintenance",
        "core-host-tests",
        "core-host-contracts",
        "core-host-runtime",
        "python-coverage-tests",
    }
    selected = {
        name: {**jobs[name], "selected": True}
        for name in [coverage, *producers]
    }
    selection = {
        "checks": selected,
        "skipped_images": [],
        "accounts": {},
        "cpu_affinity": CPUS,
    }
    monkeypatch.setattr(ci_image_dev, "select", lambda *_: selection)
    monkeypatch.setattr(ci_image_dev, "check_account_mounts", lambda *_: [])
    monkeypatch.setenv("COVERAGE_PR", "42")
    revision = {"base": "a" * 40, "commit": "b" * 40, "tree": "c" * 40}
    report = {**revision, "event": "pull_request"}
    calls = []
    scratch = tmp_path / "scratch"
    directory = tmp_path / "output"
    directory.mkdir()

    def command(_checkout, _env, scratch, _image, name, argv, **options):
        env = options["extra_env"]
        assert env["BASE_SHA"] == revision["base"]
        if name in ci_image_dev.PARALLEL_PYTEST:
            assert env["PYTEST_WORKERS"] == "2"
            assert env["CI_WORKER_BUDGET"] == str(scratch / "workers")
        else:
            assert "PYTEST_WORKERS" not in env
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
            assert env["COVERAGE_PR"] == "42"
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


def test_ci_dev_uses_the_published_image_by_digest(monkeypatch):
    recipe_key = "a" * 64
    digest = "sha256:" + "b" * 64
    identity = "sha256:" + "c" * 64
    registry = ci_image_dev.CI_REGISTRY
    pull = Mock(
        return_value=subprocess.CompletedProcess(
            [], 0, f"Digest: {digest}\n", ""
        )
    )
    inspect = Mock(return_value=identity)
    monkeypatch.setattr(ci_image_dev.subprocess, "run", pull)
    monkeypatch.setattr(ci_image_dev, "require_image", inspect)

    assert ci_image_dev.dev_image(f"depositarai-ci:{recipe_key}") == (
        identity,
        digest,
    )
    pull.assert_called_once_with(
        [
            "docker",
            "pull",
            "--platform",
            "linux/amd64",
            f"{registry}:{recipe_key}",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=ci_image_dev.PULL_TIMEOUT,
    )
    inspect.assert_called_once_with(f"{registry}@{digest}")


@pytest.mark.parametrize(
    "error", ["MANIFEST UNKNOWN", "{reference}: not found"]
)
def test_ci_dev_falls_back_for_an_unpublished_recipe(monkeypatch, error):
    recipe_key = "a" * 64
    tag = f"depositarai-ci:{recipe_key}"
    error = error.format(reference=f"{ci_image_dev.CI_REGISTRY}:{recipe_key}")
    pull = Mock(return_value=subprocess.CompletedProcess([], 1, "", error))
    inspect = Mock(return_value="local image")
    monkeypatch.setattr(ci_image_dev.subprocess, "run", pull)
    monkeypatch.setattr(ci_image_dev, "require_image", inspect)

    assert ci_image_dev.dev_image(tag) == ("local image", None)
    inspect.assert_called_once_with(tag)


@pytest.mark.parametrize(
    ("status", "output", "error", "message"),
    [
        (1, "", "registry unavailable", "could not pull CI image"),
        (0, "", "", "valid CI image registry digest"),
        (0, "Digest: bad\n", "", "valid CI image registry digest"),
    ],
)
def test_ci_dev_rejects_unknown_publication_state(
    monkeypatch, status, output, error, message
):
    pull = Mock(
        return_value=subprocess.CompletedProcess([], status, output, error)
    )
    inspect = Mock()
    monkeypatch.setattr(ci_image_dev.subprocess, "run", pull)
    monkeypatch.setattr(ci_image_dev, "require_image", inspect)

    with pytest.raises(ValueError, match=message):
        ci_image_dev.dev_image("depositarai-ci:" + "a" * 64)
    inspect.assert_not_called()


def test_ci_dev_reports_a_pull_timeout(monkeypatch, capsys):
    monkeypatch.setattr(ci_image_dev.sys, "argv", ["ci-dev"])
    monkeypatch.setattr(ci_image_dev, "git", lambda *_: str(ROOT))
    timeout = subprocess.TimeoutExpired(
        ["docker", "pull"], ci_image_dev.PULL_TIMEOUT
    )
    monkeypatch.setattr(ci_image_dev, "run_dev", Mock(side_effect=timeout))

    assert ci_image_dev.main() == 1
    assert "timed out" in capsys.readouterr().err


def test_local_receipt_uses_recorded_dispatch_evidence(tmp_path, monkeypatch):
    name = "inventory-sarif"
    job = ci_job.manifest(ROOT)[name]
    monkeypatch.setattr(
        ci_image_dev,
        "select",
        lambda *_: {
            "checks": {name: {**job, "selected": True}},
            "skipped_images": ["web"],
            "accounts": {},
            "cpu_affinity": CPUS,
        },
    )
    monkeypatch.setattr(ci_image_dev, "check_account_mounts", lambda *_: [])
    directory = tmp_path / "output"
    directory.mkdir()
    report = {"base": "base", "commit": "head", "event": "pull_request"}
    invocation = {
        "argv": ["bash", "-c", "fixture"],
        "environment_key": "environment",
    }

    def command(_checkout, _env, _scratch, _image, check_id, argv, **options):
        if check_id == name:
            env = options["extra_env"]
            assert json.loads(env["CI_SKIPPED_IMAGES"]) == ["web"]
            assert env["CI_ENVIRONMENT_KEY"] == invocation["environment_key"]
            evidence = Path(env["CI_INVOCATION_DIR"]) / f"{name}.json"
            evidence.write_text(json.dumps(invocation))
        return argv

    monkeypatch.setattr(ci_image_dev, "container_command", command)
    monkeypatch.setattr(
        ci_image_dev.subprocess,
        "run",
        lambda argv, **_: subprocess.CompletedProcess(argv, 0),
    )
    assert (
        ci_image_dev.run_lanes(
            ROOT,
            tmp_path / "environment",
            tmp_path / "scratch",
            "image",
            report,
            directory,
        )
        == 0
    )
    assert report["lanes"][name]["invocation"] == invocation
