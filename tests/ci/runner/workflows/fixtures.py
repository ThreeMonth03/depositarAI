"""Read workflow jobs, steps and dependencies from the checkout."""

from __future__ import annotations

import yaml

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
WORKFLOWS = ROOT / ".github/workflows"
PR_ACTIVITY_TYPES = ("opened", "synchronize", "reopened", "ready_for_review")
DRAFT_GATE = "github.event.pull_request.draft != true"


def workflow_jobs(name):
    workflow = yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text())
    return workflow["jobs"]


def job_needs(job):
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def workflow_job_steps(name):
    return {
        job: config.get("steps", [])
        for job, config in workflow_jobs(name).items()
    }


def setup_commands(steps):
    """List the shell commands that run before the first check of a job."""
    commands = []
    for step in steps:
        if step.get("run", "").startswith("bash scripts/ci/ci.sh"):
            break
        commands += step.get("run", "").splitlines()
    return commands


def pull_request_workflows():
    for path in sorted(WORKFLOWS.iterdir()):
        if path.suffix not in {".yml", ".yaml"}:
            continue
        # BaseLoader leaves the GitHub Actions "on" key as a string.
        workflow = yaml.load(path.read_text(encoding="utf-8"), yaml.BaseLoader)
        events = workflow["on"]
        if isinstance(events, str):
            events = [events]
        for event in ("pull_request", "pull_request_target"):
            if event in events:
                options = events[event] if isinstance(events, dict) else {}
                yield path.name, event, options or {}, workflow


def job_ancestors(jobs: dict, name: str) -> set[str]:
    ancestors = set()
    pending = [name]
    while pending:
        needs = jobs[pending.pop()].get("needs", [])
        direct = {needs} if isinstance(needs, str) else set(needs)
        pending.extend(direct - ancestors)
        ancestors.update(direct)
    return ancestors
