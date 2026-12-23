"""Enumerate the Linux amd64 images shipped by the managed deployment."""

import json
import re
from pathlib import Path

import yaml

from depositarai.operations import dockerfile, image_recipes
from depositarai.operations.recipe_hash import published_recipes

CHART = Path("deploy/k3s/chart/workloads.yaml")
OBSERVABILITY = Path("deploy/charts/observability/values.yaml")
GPU_PLUGIN = Path("deploy/k3s/gpu/device-plugin.yaml")
OFFICE_VM_EDGE = Path("deploy/edge-tls/vm.compose.json")
PIN = re.compile(r"[^@\s]+@sha256:[a-f0-9]{64}")


def built(name, recipe):
    path, _, target, base_stage, _ = recipe
    line, base = 1, None
    if alias := base_stage or target:
        stages = dockerfile.from_stages(Path(path).read_text())
        selected = next(stage for stage in stages if stage.alias == alias)
        line = selected.line
        if base_stage:
            base = selected.image
            if not dockerfile.PIN.fullmatch(base):
                raise ValueError(f"{name} requires a digest-pinned base")
    return {
        "name": name,
        "dockerfile": str(path),
        "path": str(path),
        "line": line,
        "platform": image_recipes.PLATFORM,
        "base": base,
    }


def pinned(name, image, path, prefix):
    if not PIN.fullmatch(image):
        raise ValueError(f"{name} requires a digest-pinned image")
    digest = image.rsplit("sha256:", 1)[1]
    line = next(
        n
        for n, row in enumerate(path.read_text().splitlines(), 1)
        if row.startswith(prefix) and digest in row
    )
    return {
        "name": name,
        "pin": image,
        "path": str(path),
        "line": line,
        "platform": image_recipes.PLATFORM,
    }


def chart_pins(workloads):
    # Use the first workload name for an image shared by multiple workloads.
    names = {}
    for name, workload in workloads.items():
        if "image" in workload:
            names.setdefault(workload["image"], name)
    return {name: pin for pin, name in names.items()}


def auxiliary_pins():
    observability = yaml.safe_load(OBSERVABILITY.read_text())["images"]
    for name, image in observability.items():
        yield pinned(
            f"observability-{name}", image, OBSERVABILITY, f"  {name}:"
        )
    plugin = yaml.safe_load(GPU_PLUGIN.read_text())
    (container,) = plugin["spec"]["template"]["spec"]["containers"]
    yield pinned(
        "gpu-device-plugin", container["image"], GPU_PLUGIN, "          image:"
    )
    edge = json.loads(OFFICE_VM_EDGE.read_text())["services"]["edge"]
    yield pinned(
        "office-vm-edge", edge["image"], OFFICE_VM_EDGE, '      "image":'
    )


def inventory():
    workloads = yaml.safe_load(CHART.read_text())
    builds = {
        name: built(name, recipe)
        for name, recipe in image_recipes.BUILD_RECIPES.items()
    }
    if set(builds) - {"resource-extractor", "reranker-base"} != {
        name
        for name, workload in workloads.items()
        if "image" not in workload and "imageKey" not in workload
    }:
        raise ValueError("Chart workloads and built image recipes differ")
    # CI publishes the images that have a recipe hash.
    for name, recipe in published_recipes().items():
        builds[name]["recipe"] = recipe

    images = {
        pin: pinned(name, pin, CHART, "  image:")
        for name, pin in chart_pins(workloads).items()
    }
    opensearch = image_recipes.BUILD_RECIPES["opensearch-search"]
    # The OpenSearch ARG remains part of the byte-pinned catalog recipe (#910).
    path = Path(opensearch.dockerfile)
    prefix = "ARG OPENSEARCH_BASE_IMAGE="
    (base,) = (
        row.removeprefix(prefix)
        for row in path.read_text().splitlines()
        if row.startswith(prefix)
    )
    images[base] = pinned("opensearch-base", base, path, prefix)
    return [
        *builds.values(),
        *images.values(),
        *auxiliary_pins(),
    ]


if __name__ == "__main__":
    print(json.dumps(inventory(), separators=(",", ":")))
