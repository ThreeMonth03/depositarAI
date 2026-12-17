"""Enumerate the Linux amd64 images shipped by the managed deployment."""

import json
import re
from pathlib import Path

import yaml

from search.operations.catalog.backend import APPROVED_OPENSEARCH_BASE
from search.operations.deployment import session_store, source_bundle

CHART = Path("deploy/k3s/chart/workloads.yaml")
OBSERVABILITY = Path("deploy/charts/observability/values.yaml")
GPU_PLUGIN = Path("deploy/k3s/gpu/device-plugin.yaml")
OPENSEARCH = Path("deploy/docker/opensearch/Dockerfile")
EXTRACTOR = Path("deploy/docker/extractor/Dockerfile")
PIN = re.compile(r"[^@\s]+@sha256:[a-f0-9]{64}")


def built(name, dockerfile, context=".", target="", *, base=None):
    line = 1
    if base is not None:
        line = next(
            n
            for n, row in enumerate(
                Path(dockerfile).read_text().splitlines(), 1
            )
            if row.split()[:2] == ["FROM", base]
        )
    return {
        "name": name,
        "dockerfile": str(dockerfile),
        "context": str(context),
        "target": target,
        "path": str(dockerfile),
        "line": line,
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
    return {"name": name, "pin": image, "path": str(path), "line": line}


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


def inventory():
    workloads = yaml.safe_load(CHART.read_text())
    builds = {
        name: built(
            name,
            recipe["dockerfile"],
            target="production" if name == "conversation-api" else "",
            base=recipe["bases"][-1],
        )
        for name, recipe in source_bundle.RECIPES.items()
    }
    builds["opensearch-search"] = built(
        "opensearch-search", OPENSEARCH, OPENSEARCH.parent
    )
    if set(builds) != {
        name for name, workload in workloads.items() if "image" not in workload
    }:
        raise ValueError("Chart workloads and built image recipes differ")
    builds["resource-extractor"] = built("resource-extractor", EXTRACTOR)

    images = {
        pin: pinned(name, pin, CHART, "  image:")
        for name, pin in chart_pins(workloads).items()
    }
    for name, image, path, prefix in (
        ("opensearch-base", APPROVED_OPENSEARCH_BASE, OPENSEARCH, "ARG "),
        (
            "reranker-base",
            source_bundle.RERANKER_BASE,
            Path(builds["reranker"]["dockerfile"]),
            "FROM ",
        ),
    ):
        images[image] = pinned(name, image, path, prefix)
    compose_redis = pinned(
        "compose-redis",
        session_store.REDIS_IMAGE,
        Path("search/operations/deployment/session_store.py"),
        '    "',
    )
    return [
        *builds.values(),
        *images.values(),
        *auxiliary_pins(),
        compose_redis,
    ]


if __name__ == "__main__":
    print(json.dumps(inventory(), separators=(",", ":")))
