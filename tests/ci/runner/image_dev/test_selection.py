"""Select checks for the changed files and workflow event."""

import copy
import os
import subprocess

import pytest
import yaml

from depositarai.operations import image_recipes
from depositarai.operations.shared.paths import repository_root
from scripts.ci.images import container_inventory, container_scope
from scripts.ci.runner import (
    changed_scope,
    ci_image_dev,
    ci_image_scope,
)

from .fixtures import commit

ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


pytestmark = pytest.mark.usefixtures("all_cpus")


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
    tracked = ci_image_dev.git(ROOT, "ls-files", "-z").split("\0")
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
            "GITHUB_JOB": "docs",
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
