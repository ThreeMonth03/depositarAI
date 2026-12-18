"""Select product image scans against the checked-out PR merge commit."""

import json
import os
import re
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from scripts.ci import container_inventory, container_scan
from search.operations.deployment.source_bundle import reviewed_recipes

FULL_SCAN_PATHS = {
    ".github/workflows/container-images.yml",
    "scripts/ci/container_inventory.py",
    "scripts/ci/container_scan.py",
    "scripts/ci/container_scope.py",
    "scripts/ci/install-trivy.sh",
    "scripts/ci/install-common.sh",
    "scripts/ci/tools.env",
    "scripts/ci/registry.py",
    "search/operations/deployment/source_bundle.py",
    str(container_scan.ALLOWLIST),
}
EXTRA_INPUTS = {
    "compose-redis": {"search/operations/deployment/session_store.py"},
    "opensearch-search": {
        "deploy/docker/opensearch/.dockerignore",
        "deploy/docker/opensearch/opensearch_healthcheck.py",
    },
    "resource-extractor": {
        "deploy/docker/extractor/Main.java",
        "deploy/docker/extractor/log4j2.xml",
    },
}
SHA = re.compile(r"[a-f0-9]{40}")


def matches(pattern, path):
    # Docker's globs in these reviewed contexts stay in one directory.
    return pattern.count("/") == path.count("/") and fnmatchcase(path, pattern)


def build_changed(image, paths, recipes):
    dockerfile = image["dockerfile"]
    name = image["name"]
    recipe = recipes.get(name, {})
    exact = {dockerfile, dockerfile + ".dockerignore"}
    exact.update(EXTRA_INPUTS.get(name, ()))
    exact.update(recipe.get("inputs", ()))
    return not exact.isdisjoint(paths) or any(
        matches(pattern, path)
        for pattern in recipe.get("patterns", ())
        for path in paths
    )


def image_changed(image, paths, old_pins, recipes):
    if "dockerfile" in image:
        return build_changed(image, paths, recipes)
    if image["path"] == str(container_inventory.CHART):
        return old_pins is not None and (
            old_pins.get(image["name"]) != image["pin"]
        )
    # Other registry scans follow the files where their digests are pinned.
    return image["path"] in paths


def required_images(images, paths, old_pins=None):
    """Return the inventory rows with changed build or registry inputs."""
    if paths is None or not FULL_SCAN_PATHS.isdisjoint(paths):
        return images
    recipes = reviewed_recipes()
    return [
        image
        for image in images
        if image_changed(image, paths, old_pins, recipes)
    ]


def git(cwd, *arguments):
    return subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=10,
    ).stdout


def changed_paths(cwd, base, head, *, merge_commit=True):
    if not all(SHA.fullmatch(value) for value in (base, head)):
        raise ValueError("Missing PR commit SHA")
    refs = ("HEAD", "HEAD^1") if merge_commit else ("HEAD",)
    expected = [head, base] if merge_commit else [head]
    if git(cwd, "rev-parse", *refs).decode().splitlines() != expected:
        raise ValueError("Checkout does not match the scope comparison")
    # A rename is a deletion and an addition. Both paths can affect builds.
    raw = git(cwd, "diff", "--name-only", "--no-renames", "-z", base, head)
    if len(raw) > 1024**2 or (raw and not raw.endswith(b"\0")):
        raise ValueError("Invalid PR diff")
    return set(raw[:-1].decode().split("\0")) if raw else set()


def select_images(images, environment, *, cwd, merge_commit=True):
    if environment.get("GITHUB_EVENT_NAME") != "pull_request":
        return images
    base = environment.get("CI_BASE_SHA", "")
    head = environment.get("CI_HEAD_SHA", "")
    chart = str(container_inventory.CHART)
    try:
        paths = changed_paths(cwd, base, head, merge_commit=merge_commit)
        old_pins = None
        if chart in paths:
            workloads = yaml.safe_load(git(cwd, "show", f"{base}:{chart}"))
            old_pins = container_inventory.chart_pins(workloads)
        return required_images(images, paths, old_pins)
    except (OSError, subprocess.SubprocessError, ValueError, yaml.YAMLError):
        # Shallow or stale checkout, unreadable diff, or missing old chart.
        return images


def main():
    images = container_inventory.inventory()
    selected = select_images(images, os.environ, cwd=Path.cwd())
    skipped = [image["name"] for image in images if image not in selected]
    print("images=" + json.dumps(selected, separators=(",", ":")))
    print("skipped=" + json.dumps(skipped, separators=(",", ":")))


if __name__ == "__main__":
    main()
