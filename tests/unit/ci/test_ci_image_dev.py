"""Check local CI scope and dirty-tree refusal using real Git comparisons."""

import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.ci import ci_image, ci_image_dev, ci_image_scope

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
    for name in (
        "scripts/ci/changed-scope.py",
        ".github/workflows/docs.yml",
        ".github/workflows/observability-offline.yml",
    ):
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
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
            {"docs", "observability-offline"},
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
    local, outcomes = ci_image_dev.plan(scope, "pull_request")
    assert ("private-website-browser" in outcomes) is website
    assert {name for name in outcomes if name.startswith("scan-")} == set(
        scans
    )
    assert all(outcomes[name]["result"] == "hosted" for name in scans)
    assert set(local) & ci_image_scope.PATH_FILTERED.keys() == extra
    assert {"network-probe", "core-source", "lint", "web-static"} <= set(local)


def test_push_uses_full_container_inventory(checkout, monkeypatch):
    root, base = checkout
    monkeypatch.setattr(
        ci_image_scope.container_inventory,
        "inventory",
        lambda: [{"name": "web", "dockerfile": "web/Dockerfile"}],
    )
    scope = ci_image_scope.scope(root, base, base, "push")
    assert scope["scans"] == ["scan-web"]
    assert scope["website"]
    assert scope["filtered"] == {
        "docs": False,
        "observability-offline": False,
    }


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
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert "requires a clean worktree" in result.stderr
    assert result.stdout == ""


def test_observability_lane_runs_shared_suite_with_frozen_assets():
    command = ci_image_dev.lane_command(ROOT, "observability-offline", "push")
    assert command[-1].endswith(
        "bash scripts/ci/observability-fixtures.sh "
        "/opt/ci-env/fixtures/observability"
    )


def test_core_unit_lane_uses_make_with_local_scratch(checkout):
    root, _ = checkout
    command = ci_image_dev.lane_command(root, "core-unit", "push")
    assert command == ["make", "test"]
    local, _ = ci_image_dev.plan(
        {"scans": [], "website": [], "image_gate": False, "filtered": {}},
        "push",
    )
    assert "core-unit" in local
    assert not ci_image.container_lane("core-unit")
    scratch = root / "scratch"
    scratch.mkdir()
    args = ci_image.run_command(
        root, root / "env", scratch, "image", "core-unit", command
    )
    assert f"type=bind,src={scratch / 'core-unit-tmp'},dst=/tmp" in args
