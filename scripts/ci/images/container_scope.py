"""Select product image scans against the checked-out PR merge commit."""

import argparse
import json
import os
import re
import subprocess
from fnmatch import fnmatchcase
from modulefinder import ModuleFinder
from pathlib import Path

import yaml

from depositarai.operations import image_recipes
from depositarai.operations.recipe_hash import build_files
from scripts.ci.images import (
    container_inventory,
    container_scan,
    image_python_lock,
)

FULL_SCAN_PATHS = {
    ".github/workflows/container-images.yml",
    "scripts/ci/images/container_inventory.py",
    image_recipes.BAKE,
    "scripts/ci/images/build-scan-image.sh",
    "scripts/ci/images/check-image-context.sh",
    "scripts/ci/images/image_context.py",
    "scripts/ci/images/container_scan.py",
    "scripts/ci/images/scan-container-image.sh",
    "scripts/ci/images/container_scope.py",
    "scripts/ci/install/install-tool.sh",
    "scripts/ci/install/install-common.sh",
    "scripts/ci/install/tools.env",
    "scripts/ci/images/registry.py",
    "src/depositarai/operations/image_recipes.py",
    "src/depositarai/operations/dockerfile.py",
    "src/depositarai/operations/recipe_hash.py",
    "scripts/ci/source/exception_list.py",
    str(container_scan.ALLOWLIST),
}
PYTHON_LOCK_PATHS = {
    "scripts/ci/images/python_inventory.py",
    "scripts/ci/images/image_python_lock.py",
    "scripts/ci/install/install_python_profile.py",
    str(image_python_lock.ALLOWLIST),
}
# The scan job of the extractor image also runs the tests of its client. They
# start the image with the command, user and limits of the chart.
EXTRACTOR_TESTS = "tests/integration/documents/test_extractor.py"
SHA = re.compile(r"[a-f0-9]{40}")


def matches(pattern, path):
    # Docker's globs in these reviewed contexts stay in one directory.
    return pattern.count("/") == path.count("/") and fnmatchcase(path, pattern)


def build_changed(recipe, paths):
    # Without an ignore file of its own, a Dockerfile uses the general one.
    files = {*build_files(recipe), recipe["dockerfile"] + ".dockerignore"}
    return not files.isdisjoint(paths) or any(
        matches(pattern, path)
        for pattern in recipe["patterns"]
        for path in paths
    )


def image_changed(image, paths, old_pins, recipes):
    if "dockerfile" in image:
        return build_changed(recipes[image["name"]], paths)
    if image["path"] == str(container_inventory.CHART):
        return old_pins is not None and (
            old_pins.get(image["name"]) != image["pin"]
        )
    # Other registry scans follow the files where their digests are pinned.
    return image["path"] in paths


def extractor_test_paths():
    """Return the tests, the chart they read and the modules they import."""
    checkout = Path.cwd()
    finder = ModuleFinder(path=[str(checkout), str(checkout / "src")])
    finder.run_script(EXTRACTOR_TESTS)
    files = [vars(module)["__file__"] for module in finder.modules.values()]
    return {str(container_inventory.CHART)} | {
        str((checkout / file).relative_to(checkout)) for file in files if file
    }


def required_images(images, paths, old_pins=None):
    """Return the inventory rows with changed build or registry inputs."""
    if paths is None or not FULL_SCAN_PATHS.isdisjoint(paths):
        return images
    recipes = image_recipes.reviewed_recipes()
    lock_changed = not PYTHON_LOCK_PATHS.isdisjoint(paths)
    extractor_changed = not extractor_test_paths().isdisjoint(paths)
    return [
        image
        for image in images
        if (lock_changed and image["name"] in image_python_lock.PROFILES)
        or (extractor_changed and image["name"] == "resource-extractor")
        or image_changed(image, paths, old_pins, recipes)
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
    event = environment.get("GITHUB_EVENT_NAME")
    if event not in {"pull_request", "push"} or (
        event == "push" and environment.get("CI_FULL_MAIN") == "true"
    ):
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-comparison", action="store_true")
    parser.add_argument(
        "--skipped-sarif",
        type=Path,
        help="write empty scan results for the images that are not selected",
    )
    args = parser.parse_args()
    checkout = Path.cwd()
    missing = sorted(
        path
        for path in FULL_SCAN_PATHS | PYTHON_LOCK_PATHS | {EXTRACTOR_TESTS}
        if not (checkout / path).is_file()
    )
    if missing:
        parser.error(f"Scope paths match no file: {', '.join(missing)}")
    images = container_inventory.inventory()
    selected = select_images(
        images,
        os.environ,
        cwd=checkout,
        merge_commit=not args.local_comparison,
    )
    skipped = [image["name"] for image in images if image not in selected]
    if args.skipped_sarif:
        container_scan.skipped_sarif(args.skipped_sarif, skipped)
    print("images=" + json.dumps(selected, separators=(",", ":")))
    print("skipped=" + json.dumps(skipped, separators=(",", ":")))


if __name__ == "__main__":
    main()
