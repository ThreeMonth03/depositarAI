"""Check the list of images for what Docker accepts, but we don't want."""

import sys
from collections import Counter

import yaml

from depositarai.operations import dockerfile, image_recipes

CHART = "deploy/k3s/chart/workloads.yaml"
# Without base arguments, named contexts and inherited targets, only the
# Dockerfile decides from which images a build starts.
FIELDS = {"context", "dockerfile", "target", "platforms", "tags", "args"}
REVISION = {"SOURCE_REVISION": "${SOURCE_REVISION}"}


def chart_images():
    """Return the image keys of the workloads without a pinned image."""
    keys = set()
    source = (dockerfile.ROOT / CHART).read_text(encoding="utf-8")
    for name, workload in yaml.safe_load(source).items():
        if "image" not in workload:
            keys.add(workload.get("imageKey", name))
        elif "imageKey" in workload:
            raise ValueError(f"{name} in {CHART} has an image and an imageKey")
    return keys


def target_errors(name, target):
    """A target for the file list of an image writes no image."""
    fields = {"output"} if name.endswith("-context") else {"tags", "args"}
    if extra := target.keys() - (FIELDS - {"tags", "args"} | fields):
        yield f"{name} may not have {', '.join(sorted(extra))}"
    if target.get("platforms") != [image_recipes.PLATFORM]:
        yield f"{name} needs the platform {image_recipes.PLATFORM}"
    if target.get("args", REVISION) != REVISION:
        yield f"{name} may have no argument except {REVISION}"
    if name in image_recipes.BASE_STAGES and "args" not in target:
        yield f"{name} needs the argument {REVISION}"


def errors():
    """Say what is wrong in the Bake file, with the name of the entry."""
    bake = image_recipes.bake()
    targets = bake["target"]
    for name, target in targets.items():
        yield from target_errors(name, target)
    tags = [tag for row in targets.values() for tag in row.get("tags", ())]
    for tag, count in Counter(tags).items():
        if count > 1:
            yield f"{count} targets have the tag {tag}"
    for name, recipe in image_recipes.reviewed_recipes().items():
        if recipe["patterns"] and f"{name}-context" not in targets:
            yield f"{name} needs a target {name}-context for its file list"
    group, chart = {*bake["group"]["k3s"]["targets"]}, chart_images()
    for name in sorted(chart - group):
        yield f"the group k3s needs {name}, which is in {CHART}"
    for name in sorted(group - chart):
        yield f"the group k3s has {name}, which isn't in {CHART}"
    for name in sorted(group - image_recipes.images().keys()):
        yield f"the group k3s has {name}, but there is no such image"


def main():
    try:
        found = list(errors())
    except (KeyError, OSError, TypeError, ValueError) as error:
        found = [f"{type(error).__name__}: {error}"]
    for error in found:
        print(f"{image_recipes.BAKE}: {error}", file=sys.stderr)
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main())
