"""Select manifest checks using the repository's hosted scope rules."""

from __future__ import annotations

import json
import os
import runpy
import sys
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path

import yaml

from scripts.ci.github import main_workflows
from scripts.ci.images import container_inventory, container_scope
from scripts.ci.runner.ci_job import manifest

WORKFLOWS = Path(".github/workflows")
FULL_PUSH_WORKFLOWS = {
    Path(path).stem for path in main_workflows.FULL_PUSH_GATES
}


@cache
def workflow(path: Path):
    return yaml.safe_load(path.read_text())


def paths_trigger(path: Path, event: str, paths: set[str]) -> bool:
    # PyYAML applies YAML 1.1 boolean rules to the unquoted GitHub key "on".
    document = workflow(path)
    events = document.get("on", document.get(True))
    if event not in events:
        return False
    options = events[event]
    patterns = options.get("paths") if isinstance(options, dict) else None
    return patterns is None or any(
        fnmatchcase(path, pattern)
        and ("**" in pattern or path.count("/") == pattern.count("/"))
        for path in paths
        for pattern in patterns
    )


def hosted_env(checkout: Path, job: dict) -> dict | None:
    """Read the variables that the workflow gives to a check's step."""
    path = checkout / WORKFLOWS / f"{job['workflow']}.yml"
    definition = workflow(path)["jobs"].get(job["job"], {})
    for step in definition.get("steps", ()):
        if step.get("name") == job["step"]:
            return {**definition.get("env", {}), **step.get("env", {})}
    return None


def image_scopes(images: list[dict]) -> dict[str, list[dict]]:
    return {
        "images": images,
        "built_images": [image for image in images if "dockerfile" in image],
        "extractor_image": [
            image for image in images if image["name"] == "resource-extractor"
        ],
    }


def selected_checks(jobs, workflows, selectors, matrix):
    checks = {}
    for name, job in jobs.items():
        selector = job.get("scope", "workflow")
        enabled = workflows[job["workflow"]]
        if enabled and matrix.get(selector):
            for image in matrix[selector]:
                suffix = image["name"]
                checks[f"{name}-{suffix}"] = {
                    **job,
                    "id": name,
                    "image": image,
                    "needs": [
                        f"{need}-{suffix}" for need in job.get("needs", ())
                    ],
                    "selected": True,
                }
        else:
            checks[name] = {
                **job,
                "id": name,
                "selected": enabled and selectors.get(selector, False),
            }
    return checks


def scope(checkout: Path, base: str, head: str, event: str) -> dict:
    full_main = (
        "false" if os.environ.get("CI_FULL_MAIN") == "false" else "true"
    )
    comparison = {
        "GITHUB_EVENT_NAME": event,
        "CI_BASE_SHA": base,
        "CI_HEAD_SHA": head,
        "CI_FULL_MAIN": full_main,
    }
    jobs = manifest(checkout)
    paths = container_scope.changed_paths(
        checkout, base, head, merge_commit=False
    )
    workflows = {
        name: paths_trigger(checkout / WORKFLOWS / f"{name}.yml", event, paths)
        for name in {job["workflow"] for job in jobs.values()}
    }
    if event == "push":
        workflows["verify-main-tree"] = True
    if event == "push" and full_main == "false":
        workflows.update(dict.fromkeys(FULL_PUSH_WORKFLOWS, False))
    changed_jobs = runpy.run_path(
        str(checkout / "scripts/ci/runner/changed-scope.py")
    )["changed_jobs"]
    scoped_jobs = changed_jobs(comparison, cwd=checkout)
    images = container_scope.select_images(
        container_inventory.inventory(),
        comparison,
        cwd=checkout,
        merge_commit=False,
    )
    selectors = {
        "workflow": True,
        "pull_request": event == "pull_request",
        "website": "private-website" in scoped_jobs,
        "docs": "docs" in scoped_jobs,
        "browser": "private-website-browser" in scoped_jobs,
    }
    checks = selected_checks(jobs, workflows, selectors, image_scopes(images))
    for check in checks.values():
        if check["container"] and "hosted" not in check:
            check["hosted_env"] = hosted_env(checkout, check)
    return {
        "checks": checks,
        "cpu_affinity": sorted(os.sched_getaffinity(0)),
    }


if __name__ == "__main__":
    selection = scope(Path.cwd(), *sys.argv[1:])
    selection["accounts"] = {
        name: Path("/etc", name).read_text() for name in ("passwd", "group")
    }
    print(json.dumps(selection))
