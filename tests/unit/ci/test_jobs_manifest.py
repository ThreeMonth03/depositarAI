"""Require a manifest entry for each hosted workflow check step."""

from collections import defaultdict
from pathlib import Path

import pytest
import yaml

from scripts.ci.ci_image_scope import WORKFLOWS, manifest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[3]

# These steps set up tools or caches, record producer inputs, or perform
# reporting and cleanup on data already checked elsewhere in the workflow.
WORKFLOW_PLUMBING = {
    "Identify the runner Python",
    "Install only the locked Python lint tools",
    "Install verified Hadolint, actionlint and reviewdog",
    "ci-tools",
    "npm ci --prefix web --ignore-scripts --no-audit --no-fund",
    "Install verified Helm and Trivy",
    "Fetch and verify Helm and kubeconform before the offline tests",
    "Fetch and verify staging API schemas",
    "Record actual checkout",
    "Install and self-test the verified secret scanner",
    "Require checked source before product checks",
    "Install verified Docker Compose",
    "Configure the Docker Hub pull mirror",
    "Reject cancelled workflow",
    "Select affected specialist gate",
    "Report unaffected gate",
    "Record checkout for Anubis policy",
    "Record checkout for native authorization policy",
    "Record checkout for public runtime policy",
    "Record checkout for gateway shard A",
    "Record checkout for gateway shard B",
    "Prepare Docker Engine, Compose and the pull mirror",
    "Make space for the reranker build and layer archive",
    "Install verified Trivy",
    "Read Dependabot commit authors",
    "Install locked documentation dependencies",
    "Install the locked detector",
    "Prepare verified Helm and schema validator",
}
SETUP_ACTIONS = {
    "./.github/actions/checkout-tests",
    "actions/cache/restore",
    "actions/cache/save",
    "actions/checkout",
    "actions/download-artifact",
    "actions/setup-node",
    "actions/setup-python",
    "actions/upload-artifact",
}


def check_steps(workflows):
    for workflow in sorted(workflows.iterdir()):
        if workflow.suffix not in {".yml", ".yaml"}:
            continue
        for job, definition in yaml.safe_load(workflow.read_text())[
            "jobs"
        ].items():
            for step in definition.get("steps", []):
                run = step.get("run")
                action = step.get("uses", "").split("@", 1)[0]
                if run is not None:
                    name = step.get("name", step.get("id", run))
                    if name not in WORKFLOW_PLUMBING:
                        yield (workflow.stem, job, name), run
                elif action not in SETUP_ACTIONS:
                    yield (
                        (workflow.stem, job, step.get("name", action)),
                        action,
                    )


def test_manifest_covers_hosted_check_steps_in_both_directions():
    workflow_checks = list(check_steps(ROOT / WORKFLOWS))
    steps = dict(workflow_checks)
    assert len(workflow_checks) == len(steps), "duplicate check step selector"
    declared = defaultdict(list)
    for name, job in manifest(ROOT).items():
        location = (job["workflow"], job["job"], job["step"])
        declared[location].append(name)
        assert isinstance(job["container"], bool), name
        assert "command" in job or "hosted" in job, name
        if "match" in job and location in steps:
            assert job["match"] in {
                line.strip() for line in steps[location].splitlines()
            }, name

    missing = sorted(steps.keys() - declared.keys())
    orphaned = sorted(
        name
        for location in declared.keys() - steps.keys()
        for name in declared[location]
    )
    assert not missing and not orphaned, f"{missing=} {orphaned=}"
