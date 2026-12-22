"""Keep hosted workflow calls and manifest job IDs in sync."""

import os
import re
from collections import Counter
from pathlib import Path

import pytest
import tomllib
import yaml

from scripts.ci.ci_image_dev import git
from scripts.ci.ci_image_scope import WORKFLOWS
from scripts.ci.ci_job import MANIFEST, manifest
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
ROOT = repository_root()
REMAINING = Path("scripts/ci/remaining-ci-image-ids.txt")
CI_IMAGE = "${{ needs.prepare-ci-image.outputs.image }}"
CALL = re.compile(r"bash scripts/ci/ci\.sh ([a-z][a-z0-9-]*)")

# Checkout, runtime setup, cache and artifact transfer.
SETUP_ACTIONS = {
    "./.github/actions/checkout-tests",
    "./.github/actions/ci-image-env",
    "./.github/actions/ci-image-receipt",
    "actions/cache/restore",
    "actions/cache/save",
    "actions/checkout",
    "actions/download-artifact",
    "actions/setup-node",
    "actions/setup-python",
    "actions/upload-artifact",
}
# Existing hosted environment setup and workflow control. The first validate
# gate must read GitHub job results before the repository is checked out.
SETUP_RUNS = {
    "Compute CI image and environment keys",
    "Resolve CI image digest",
    "Provision or link the lock environment",
    "Mark checkout safe for the container user",
    "Write CI receipt",
    "ci-tools",
    "Install verified Helm and Trivy",
    "Install and self-test the verified secret scanner",
    "Install verified Docker Compose",
    "Configure the Docker Hub pull mirror",
    "Prepare Docker Engine, Compose and the pull mirror",
    "Make space for the reranker build and layer archive",
    "Install verified Trivy",
    "Install locked documentation dependencies",
    "Install the locked detector",
}
WORKFLOW_CONTROL = {
    "Record actual checkout",
    "Require checked source before product checks",
    "Reject cancelled workflow",
    "Select full mode outside main pushes",
    "Select affected specialist gate",
    "Report unaffected gate",
    "Require successful container security checks",
    "Record checkout for Anubis policy",
    "Record checkout for native authorization policy",
    "Record checkout for public runtime policy",
    "Record checkout for gateway shard A",
    "Record checkout for gateway shard B",
    "Read Dependabot commit authors",
}
PLATFORM_STEPS = {
    ("ci", "validate", "Require successful core jobs"): "validate-jobs",
    (
        "container-images",
        "publish",
        "github/codeql-action/upload-sarif",
    ): "publish",
    (
        "container-images",
        "publish",
        "Upload additional container SARIF runs",
    ): "publish-overflow",
    (
        "dependency-security",
        "dependency-review",
        "actions/dependency-review-action",
    ): "dependency-review",
}


def workflow_jobs(workflows):
    for workflow in sorted(workflows.iterdir()):
        if workflow.suffix not in {".yml", ".yaml"}:
            continue
        document = yaml.safe_load(workflow.read_text())
        for job, definition in document["jobs"].items():
            yield (workflow.stem, job), definition


def workflow_steps(workflows):
    for (workflow, job), definition in workflow_jobs(workflows):
        matrix = bool(definition.get("strategy", {}).get("matrix"))
        for step in definition.get("steps", []):
            yield workflow, job, matrix, step


def step_id(workflow, job, step):
    run = step.get("run")
    action = step.get("uses", "").split("@", 1)[0]
    name = step.get("name", step.get("id", action or run))
    location = (workflow, job, name)
    if action and run is not None:
        pytest.fail(f"{location}: step cannot combine an action and a command")
    if action in SETUP_ACTIONS:
        return None
    if location in PLATFORM_STEPS:
        assert action or isinstance(run, str), location
        return PLATFORM_STEPS[location]
    if isinstance(run, str):
        if call := CALL.fullmatch(run):
            return call[1]
        if name in SETUP_RUNS or name in WORKFLOW_CONTROL:
            return None
        pytest.fail(
            f"{location}: expected one bash scripts/ci/ci.sh <ID> call"
        )
    pytest.fail(f"{location}: step kind is outside the allowlist")


def check_calls(workflows, jobs):
    counts = Counter()
    for workflow, job, matrix, step in workflow_steps(workflows):
        name = step_id(workflow, job, step)
        if name is None:
            continue
        counts[name] += 1
        assert counts[name] == 1 or matrix, f"{name}: duplicate without matrix"
        assert name in jobs, f"{name}: missing manifest ID"
        entry = jobs[name]
        assert (workflow, job) == (entry.get("workflow"), entry.get("job")), (
            name
        )
        assert step.get(
            "name", step.get("uses", "").split("@")[0] or None
        ) == (entry.get("step")), name
        if name not in PLATFORM_STEPS.values():
            assert entry.get("command"), f"{name}: missing command"
    return counts.keys()


def check_manifest(workflows, jobs):
    called = check_calls(workflows, jobs)
    for name, entry in jobs.items():
        assert isinstance(entry["container"], bool), name
        parent = entry.get("covered_by")
        if parent is not None:
            assert entry.get("local", entry).get("command"), (
                f"{name}: missing component command"
            )
            assert parent in called, f"{name}: missing hosted parent {parent}"
        else:
            assert name in called, f"{name}: orphaned manifest ID"


def test_manifest_covers_hosted_check_steps_in_both_directions():
    check_manifest(ROOT / WORKFLOWS, manifest(ROOT))


def guarded_events(definition):
    condition = definition.get("if", "")
    condition = condition.removeprefix("${{").removesuffix("}}").strip()
    condition = condition.removeprefix("always() && ")
    condition = condition.removeprefix(
        "github.event.pull_request.draft != true && "
    )
    if condition in (
        "",
        "github.event.pull_request.draft != true",
        "(github.event_name != 'push' || "
        "needs.prepare-ci-image.result != 'skipped')",
        "always() && !cancelled()",
        "!cancelled()",
        "steps.scope.outputs.run != 'false'",
    ):
        return None
    match = re.fullmatch(r"github\.event_name == '([a-z_]+)'", condition)
    assert match, f"unsupported hosted condition {condition!r}"
    return {match[1]}


def test_ci_image_hosted_events_match_workflow_conditions():
    definitions = dict(workflow_jobs(ROOT / WORKFLOWS))
    for name, entry in manifest(ROOT).items():
        if entry.get("environment") != "ci-image":
            continue
        job = definitions[entry["workflow"], entry["job"]]
        step = next(step for step in job["steps"] if step.get("id") == name)
        job_events = guarded_events(job)
        guards = [
            events for events in (job_events, guarded_events(step)) if events
        ]
        expected = sorted(set.intersection(*guards)) if guards else None
        assert entry.get("hosted_events") == expected, name
        job_guard = expected is not None and job_events == set(expected)
        assert entry.get("hosted_event_guard") == (
            "job" if job_guard else None
        ), name


def test_migrated_core_and_k3s_checks_use_the_same_local_command():
    jobs = manifest(ROOT)
    for name in (
        "core-unit",
        "core-shell",
        "core-syntax",
        "core-host-tests",
        "core-host-contracts",
        "core-host-runtime",
        "k3s-lint",
    ):
        entry = jobs[name]
        assert entry["environment"] == "ci-image", name
        assert entry.get("local", entry)["command"] == entry["command"], name


def docker_free(jobs):
    return {
        name
        for name, job in jobs.items()
        if not job["container"] and "command" in job
    }


def remaining_ids(source):
    return {line for line in source.splitlines() if line and line[0] != "#"}


def hosted_publishers(jobs, definitions, eligible):
    locations = {
        location
        for location, definition in definitions.items()
        if any(
            definition.get("permissions", {}).get(scope) == "write"
            for scope in ("issues", "security-events")
        )
    }
    return {
        name
        for name in eligible
        if (jobs[name].get("workflow"), jobs[name].get("job")) in locations
    }


def check_environments(jobs, definitions, remaining, previous):
    eligible = docker_free(jobs)
    migrated = set()
    for name, entry in jobs.items():
        parent = jobs[entry["covered_by"]] if "covered_by" in entry else entry
        location = (parent["workflow"], parent["job"])
        definition = definitions[location]
        image = definition.get("container", {}).get("image")
        in_image = image == CI_IMAGE and "command" in entry
        if in_image:
            assert name in eligible, (
                f"{name}: CI image requires a Docker-free check"
            )
            needs = definition["needs"]
            if isinstance(needs, str):
                needs = [needs]
            assert "prepare-ci-image" in needs, name
            checks = {
                step["id"]
                for step in definition["steps"]
                if step.get("run") == f"bash scripts/ci/ci.sh {name}"
            }
            assert checks == {name}, f"{name}: receipt requires a step ID"
            migrated.add(name)
        expected = "ci-image" if in_image else None
        assert entry.get("environment") == expected, (
            f"{name}: environment drift"
        )
    # Platform publishing jobs and source-bound receipts run on the host.
    infrastructure = hosted_publishers(jobs, definitions, eligible)
    infrastructure.update({"verify-main-tree", "release-image-receipt"})
    pending = eligible - migrated - infrastructure
    assert remaining == pending, "update remaining CI image IDs"
    assert remaining <= previous, "remaining CI image IDs must only shrink"


def test_ci_image_matches_manifest_and_remaining_ids_only_shrink():
    base = os.environ.get("BASE_SHA") or "origin/main"
    comparison = git(ROOT, "merge-base", "--", base, "HEAD")
    if git(ROOT, "ls-tree", comparison, "--", str(REMAINING)):
        previous = remaining_ids(
            git(ROOT, "show", f"{comparison}:{REMAINING}")
        )
    else:
        original = tomllib.loads(git(ROOT, "show", f"{comparison}:{MANIFEST}"))
        previous = docker_free(original["jobs"])
    check_environments(
        manifest(ROOT),
        dict(workflow_jobs(ROOT / WORKFLOWS)),
        remaining_ids((ROOT / REMAINING).read_text()),
        previous,
    )


@pytest.mark.parametrize(
    "needs", ["prepare-ci-image", ["other", "prepare-ci-image"]]
)
def test_migrating_a_check_shrinks_the_remaining_list(needs):
    jobs = {
        "fixture": {
            "workflow": "ci",
            "job": "lint",
            "container": False,
            "command": "make test",
        },
        "local-component": {
            "covered_by": "fixture",
            "container": False,
            "local": {"command": "make test"},
        },
    }
    job = {}
    definitions = {("ci", "lint"): job}
    check_environments(jobs, definitions, {"fixture"}, {"fixture"})
    job.update(
        container={"image": CI_IMAGE},
        needs=needs,
        steps=[{"id": "fixture", "run": "bash scripts/ci/ci.sh fixture"}],
    )
    with pytest.raises(AssertionError, match="environment drift"):
        check_environments(jobs, definitions, set(), {"fixture"})
    jobs["fixture"]["environment"] = "ci-image"
    with pytest.raises(AssertionError, match="update remaining"):
        check_environments(jobs, definitions, {"fixture"}, {"fixture"})
    check_environments(jobs, definitions, set(), {"fixture"})


def test_unmigrating_a_check_cannot_grow_the_remaining_list():
    jobs = {
        "fixture": {
            "workflow": "ci",
            "job": "lint",
            "container": False,
            "command": "make test",
        }
    }
    with pytest.raises(AssertionError, match="must only shrink"):
        check_environments(jobs, {("ci", "lint"): {}}, {"fixture"}, set())


@pytest.fixture
def check_fixture(tmp_path):
    step = {"run": "bash scripts/ci/ci.sh fixture"}
    definition = {"steps": [step]}
    jobs = {
        "fixture": {
            "workflow": "fixture",
            "job": "checks",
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


def test_repeated_id_requires_a_declared_matrix(check_fixture):
    definition, _, check = check_fixture
    definition["steps"].append(dict(definition["steps"][0]))
    with pytest.raises(AssertionError, match="duplicate without matrix"):
        check()
    definition["strategy"] = {"matrix": {"image": ["one", "two"]}}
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
        diagnostic = "orphaned manifest ID"
    else:
        jobs.clear()
        diagnostic = "missing manifest ID"
    with pytest.raises(AssertionError, match=diagnostic):
        check()
