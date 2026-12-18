"""Select the CI image lanes using the repository's hosted scope rules."""

from __future__ import annotations

import json
import runpy
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from scripts.ci import container_inventory

if __package__:
    from scripts.ci import container_scope
    from scripts.ci.ci_image import SITE_LANES
else:
    import container_scope
    from ci_image import SITE_LANES

PATH_FILTERED = {
    "docs": "docs",
    "observability-offline": "observability-offline",
}


def paths_trigger(workflow: Path, event: str, paths: set[str]) -> bool:
    events = yaml.safe_load(workflow.read_text())[True]  # YAML 1.1 "on".
    if event not in events:
        return False
    patterns = (events[event] or {}).get("paths")
    for path in paths:
        # GitHub's single star cannot cross a directory separator.
        for pattern in patterns or ("**",):
            if "**" in pattern:
                if fnmatchcase(path, pattern):
                    return True
            elif path.count("/") == pattern.count("/") and fnmatchcase(
                path, pattern
            ):
                return True
    return False


def scope(checkout: Path, base: str, head: str, event: str) -> dict:
    comparison = {
        "GITHUB_EVENT_NAME": event,
        "CI_BASE_SHA": base,
        "CI_HEAD_SHA": head,
    }
    scope_file = checkout / "scripts/ci/changed-scope.py"
    changed_jobs = runpy.run_path(str(scope_file))["changed_jobs"]
    website = "private-website" in changed_jobs(comparison, cwd=checkout)
    images = container_scope.select_images(
        container_inventory.inventory(),
        comparison,
        cwd=checkout,
        merge_commit=False,
    )
    paths = container_scope.changed_paths(
        checkout, base, head, merge_commit=False
    )
    filtered = {
        lane: paths_trigger(
            checkout / f".github/workflows/{workflow}.yml", event, paths
        )
        for lane, workflow in PATH_FILTERED.items()
    }
    return {
        "website": sorted(SITE_LANES | {"private-website"}) if website else [],
        "scans": ["scan-" + image["name"] for image in images],
        "filtered": filtered,
        "image_gate": (
            checkout / "scripts/ci/container_security.py"
        ).is_file(),
    }


if __name__ == "__main__":
    print(json.dumps(scope(Path.cwd(), *sys.argv[1:])))
