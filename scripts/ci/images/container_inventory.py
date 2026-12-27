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
FRONT_PROXY_COMPOSE = Path("deploy/edge-tls/vm.compose.json")
PIN = re.compile(r"[^@\s]+@sha256:[a-f0-9]{64}")


def built(name, recipe):
    path = recipe["dockerfile"]
    base = dockerfile.base_stage(Path(path).read_text(), recipe["target"])
    if not dockerfile.PIN.fullmatch(base.image):
        raise ValueError(f"{name} requires a digest-pinned base")
    return {
        "name": name,
        "dockerfile": path,
        "path": path,
        "line": base.line,
        "platform": image_recipes.PLATFORM,
        "base": base.image,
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
    # Keep the scan name for the image of the front proxy on either host type.
    edge = json.loads(FRONT_PROXY_COMPOSE.read_text())["services"]["edge"]
    yield pinned(
        "office-vm-edge", edge["image"], FRONT_PROXY_COMPOSE, '      "image":'
    )


def inventory():
    workloads = yaml.safe_load(CHART.read_text())
    builds = {
        name: built(name, recipe)
        for name, recipe in image_recipes.reviewed_recipes().items()
    }
    # CI publishes the images that have a recipe hash.
    for name, recipe in published_recipes().items():
        builds[name]["recipe"] = recipe

    images = {
        pin: pinned(name, pin, CHART, "  image:")
        for name, pin in chart_pins(workloads).items()
    }
    return [
        *builds.values(),
        *images.values(),
        *auxiliary_pins(),
    ]


if __name__ == "__main__":
    print(json.dumps(inventory(), separators=(",", ":")))
