"""Keep hosted workflow calls and manifest job IDs in sync."""

import re
from collections import Counter

import pytest
import yaml

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner.ci_image_scope import WORKFLOWS
from scripts.ci.runner.ci_job import manifest

ROOT = repository_root()
CI_IMAGE = "${{ needs.prepare-ci-image.outputs.image }}"
CALL = re.compile(r'bash scripts/ci/ci\.sh ([a-z][a-z0-9-]*|"\$SUITE")')

# Checkout, runtime setup, cache, artifact transfer, signatures and publishing.
SETUP_ACTIONS = {
    "actions/attest",
    "actions/cache/restore",
    "actions/cache/save",
    "actions/checkout",
    "actions/configure-pages",
    "actions/deploy-pages",
    "actions/download-artifact",
    "actions/setup-node",
    "actions/setup-python",
    "actions/upload-artifact",
    "actions/upload-pages-artifact",
}
PLATFORM_ACTIONS = manifest(ROOT, "platform")
# Steps that prepare the runner or decide what runs.
CONTROL_STEPS = {
    "Compute the key of the CI image",
    "Resolve CI image digest",
    "ci-tools",
    "Install verified Helm and Trivy",
    "Configure the Docker Hub pull mirror",
    "Prepare Docker Engine, Compose and the pull mirror",
    "Make space for the reranker build and layer archive",
    "Install verified Trivy",
    "Install locked documentation dependencies",
    "Install the locked detector",
    "Install the locked packages",
    "Download the country database",
    "Install the npm packages of the website",
    "Require the jobs before this check",
    "Require every core job",
    "Require every website job",
    "Select full mode outside main pushes",
    "Select affected specialist gate",
    "Require successful container security checks",
    "Install verified Gitleaks",
}
# These checks need no Docker and no CI image: they use the plain runner,
# because the image would only add a pull and a package token. Every other
# check without Docker runs in the CI image.
RUNNER_CHECKS = {
    "chart-config",
    "container-image-security",
    "contribution",
    "docs",
    "duplication",
    "handbook",
    "install",
    "inventory",
    "main-alert",
    "partition-container-sarif",
    "public-description",
    "verify-main-tree",
}
# This job repeats every step of the scan job with permission to publish.
REPEATED_JOBS = {("container-images", "release-images"): "scan"}


def workflow_jobs(workflows):
    for workflow in sorted(workflows.iterdir()):
        if workflow.suffix not in {".yml", ".yaml"}:
            continue
        document = yaml.safe_load(workflow.read_text())
        for job, definition in document["jobs"].items():
            if original := REPEATED_JOBS.get((workflow.stem, job)):
                repeated = document["jobs"][original]["steps"]
                assert definition["steps"] == repeated, job
                continue
            yield (workflow.stem, job), definition


def step_ids(location, definition, step):
    """List the manifest IDs that one workflow step runs."""
    run = step.get("run")
    action = step.get("uses", "").split("@", 1)[0]
    name = step.get("name", step.get("id", action or run))
    if action in SETUP_ACTIONS and run is None:
        return []
    if action in PLATFORM_ACTIONS and run is None:
        entry = PLATFORM_ACTIONS[action]
        assert entry.get("reason", "").strip(), f"{action}: missing reason"
        assert entry.get("role") in {"check", "report"}, action
        if entry["role"] == "check":
            assert entry["name"] == definition["name"]
            assert entry["condition"] == definition["if"]
        return []
    if action:
        pytest.fail(f"{(*location, name)}: action is outside the allowlist")
    call = CALL.fullmatch(run)
    if call and call[1] == '"$SUITE"':
        env = definition.get("env", {}) | step.get("env", {})
        assert env["SUITE"] == "${{ matrix.suite }}"
        return definition["strategy"]["matrix"]["suite"]
    if call:
        return [call[1]]
    if name not in CONTROL_STEPS:
        pytest.fail(f"{(*location, name)}: expected one bash ci.sh <ID> call")
    return []


def check_manifest(workflows, jobs):
    counts = Counter()
    for location, definition in workflow_jobs(workflows):
        for step in definition.get("steps", []):
            for name in step_ids(location, definition, step):
                counts[name] += 1
                assert name in jobs, f"{name}: missing manifest ID"
                entry = jobs[name]
                assert (*location, step.get("name")) == (
                    entry["workflow"],
                    entry["job"],
                    entry["step"],
                ), name
                assert entry["command"], name
                assert isinstance(entry["container"], bool), name
    assert counts == Counter(jobs.keys()), "every ID needs one workflow step"


def test_manifest_covers_hosted_check_steps_in_both_directions():
    check_manifest(ROOT / WORKFLOWS, manifest(ROOT))
    used = {
        step.get("name", step.get("id"))
        for _, definition in workflow_jobs(ROOT / WORKFLOWS)
        for step in definition.get("steps", [])
    }
    assert used >= CONTROL_STEPS


def checks_on_the_runner(jobs, definitions):
    """Name the checks that need no Docker and still miss the CI image."""
    on_runner = set()
    for name, entry in jobs.items():
        definition = definitions[entry["workflow"], entry["job"]]
        image = definition.get("container", {}).get("image")
        assert not (image and entry["container"]), (
            f"{name}: the CI image has no Docker"
        )
        if image == CI_IMAGE:
            assert "prepare-ci-image" in definition["needs"], name
        elif not entry["container"]:
            on_runner.add(name)
    return on_runner


def test_checks_without_docker_run_in_the_ci_image():
    jobs = manifest(ROOT)
    definitions = dict(workflow_jobs(ROOT / WORKFLOWS))
    assert checks_on_the_runner(jobs, definitions) == RUNNER_CHECKS
    for name, entry in jobs.items():
        if "suites" in entry and not entry["container"]:
            assert "local" not in entry, f"{name}: runs another command"
        promised = "networking disabled" in entry["step"]
        assert entry.get("offline", False) or not promised, name
    definitions["ci", "lint"] = {}
    assert "lint" in checks_on_the_runner(jobs, definitions)


@pytest.fixture
def check_fixture(tmp_path):
    step = {"name": "Check", "run": "bash scripts/ci/ci.sh fixture"}
    definition = {"steps": [step]}
    jobs = {
        "fixture": {
            "workflow": "fixture",
            "job": "checks",
            "step": "Check",
            "command": "make test",
            "container": False,
        }
    }

    def check():
        (tmp_path / "fixture.yml").write_text(
            yaml.safe_dump({"jobs": {"checks": definition}})
        )
        check_manifest(tmp_path, jobs)

    return definition, jobs, check


@pytest.mark.parametrize(
    "run",
    [
        "make test",
        "bash scripts/ci/ci.sh fixture extra",
        "bash scripts/ci/ci.sh fixture && make test",
        "bash scripts/ci/ci.sh fixture\nmake test",
        "bash scripts/ci/ci.sh fixture\n",
    ],
)
def test_check_rejects_other_commands(check_fixture, run):
    definition, _, check = check_fixture
    definition["steps"][0]["run"] = run
    with pytest.raises(pytest.fail.Exception, match="expected one bash"):
        check()


def test_one_step_runs_each_id(check_fixture):
    definition, jobs, check = check_fixture
    check()
    definition["steps"].append(dict(definition["steps"][0]))
    with pytest.raises(AssertionError, match="needs one workflow step"):
        check()
    suites = ["fixture", "other"]
    definition["strategy"] = {"matrix": {"suite": suites}}
    definition["steps"] = [
        {
            "name": "Check",
            "env": {"SUITE": "${{ matrix.suite }}"},
            "run": 'bash scripts/ci/ci.sh "$SUITE"',
        }
    ]
    with pytest.raises(AssertionError, match="other: missing manifest ID"):
        check()
    jobs["other"] = dict(jobs["fixture"])
    check()


def test_platform_check_requires_a_reason(check_fixture, monkeypatch):
    definition, _, check = check_fixture
    action = "example/platform"
    definition["steps"].insert(0, {"uses": action + "@v1"})
    monkeypatch.setitem(PLATFORM_ACTIONS, action, {"role": "check"})
    with pytest.raises(AssertionError, match="reason"):
        check()


def test_non_check_step_must_be_allowlisted(check_fixture):
    definition, _, check = check_fixture
    definition["steps"].insert(0, {"uses": "example/other-action@v1"})
    with pytest.raises(pytest.fail.Exception, match="outside the allowlist"):
        check()


@pytest.mark.parametrize("missing", ["workflow call", "manifest ID"])
def test_workflow_and_manifest_cannot_drift(check_fixture, missing):
    definition, jobs, check = check_fixture
    if missing == "workflow call":
        definition["steps"].clear()
        diagnostic = "needs one workflow step"
    else:
        jobs.clear()
        diagnostic = "missing manifest ID"
    with pytest.raises(AssertionError, match=diagnostic):
        check()
