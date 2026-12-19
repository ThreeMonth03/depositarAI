"""Check local CI scope and dirty-tree refusal using real Git comparisons."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.ci import (
    ci_image,
    ci_image_dev,
    ci_image_receipt,
    ci_image_scope,
    ci_job,
)

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[3]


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
        "core-host-tests",
        "core-host-contracts",
        "core-host-runtime",
        "search-tests",
    } <= local.keys()
    assert outcomes["core-host-runtime-docker"]["result"] == "hosted"
    for stage in ("api-images", "core-api"):
        assert outcomes[stage]["result"] == "hosted"
        assert stage not in local


def test_push_uses_full_container_inventory(checkout, monkeypatch):
    root, base = checkout
    monkeypatch.setattr(
        ci_image_scope.container_inventory,
        "inventory",
        lambda: [{"name": "web", "dockerfile": "web/Dockerfile"}],
    )
    scope = ci_image_scope.scope(root, base, base, "push")
    local, outcomes = ci_image_dev.plan(scope)
    assert outcomes["scan-web"]["result"] == "hosted"
    assert outcomes["private-website-browser"]["result"] == "hosted"
    assert outcomes["contribution"]["result"] == "skipped"
    assert outcomes["python-audit"]["result"] == "hosted"
    assert {"docs", "observability-offline"}.isdisjoint(local)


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


def test_observability_lane_runs_shared_suite_with_frozen_assets():
    jobs = ci_job.manifest(ROOT)
    workflow = ROOT / ci_image_scope.WORKFLOWS / "observability-offline.yml"
    assert ci_image_scope.paths_trigger(
        workflow,
        "pull_request",
        {"tests/integration/public_entry/test_product_health_alerts.py"},
    )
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
    args = ci_image.run_command(
        root, root / "env", scratch, "image", "core-unit", command
    )
    assert f"type=bind,src={scratch / 'core-unit-tmp'},dst=/tmp" in args


def test_hosted_receipt_includes_failed_and_unreached_checks():
    jobs = ci_job.manifest(ROOT)
    results = ci_image_receipt.job_results(
        jobs,
        "lint",
        {
            "lint": {"outcome": "success"},
            "embedded-programs": {"outcome": "failure"},
        },
    )
    assert results == {
        "lint": {"result": "pass"},
        "embedded-programs": {"result": "fail"},
        "python-types": {"result": "skipped"},
    }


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
    event, pr_outcome, source_outcome, passed
):
    jobs = ci_job.manifest(ROOT)
    steps = {
        "catalog-summary": {"outcome": pr_outcome},
        "public-diff": {"outcome": pr_outcome},
        "core-source": {"outcome": source_outcome},
    }
    lanes = ci_image_receipt.job_results(jobs, "core-source", steps)
    assert lanes.keys() == steps.keys()
    assert ci_image_receipt.job_passed(jobs, lanes, event) is passed
