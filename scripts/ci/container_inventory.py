"""Enumerate the Linux amd64 images shipped by the managed deployment."""

import json
import re
from pathlib import Path

import yaml

from search.catalog import embedding
from search.operations.catalog.backend import APPROVED_OPENSEARCH_BASE
from search.operations.deployment import (
    composition,
    session_store,
    source_bundle,
)

CHART = Path("deploy/k3s/chart/workloads.yaml")
OBSERVABILITY = Path("deploy/charts/observability/values.yaml")
GPU_PLUGIN = Path("deploy/k3s/gpu/device-plugin.yaml")
OPENSEARCH = Path("deploy/docker/opensearch/Dockerfile")
EXTRACTOR = Path("deploy/docker/extractor/Dockerfile")
OLLAMA = Path("deploy/docker/ollama/Dockerfile")
REDIS = Path("deploy/docker/redis/Dockerfile")
PIN = re.compile(r"[^@\s]+@sha256:[a-f0-9]{64}")


def built(
    name, dockerfile, context: str | Path = ".", target="", *, base=None
):
    line = 1
    if base is not None or target:
        tokens = slice(0, 2) if base else slice(-2, None)
        match = ["FROM", base] if base else ["AS", target]
        lines = Path(dockerfile).read_text().splitlines()
        line = next(
            n
            for n, row in enumerate(lines, 1)
            if row.startswith("FROM ") and row.split()[tokens] == match
        )
    return {
        "name": name,
        "dockerfile": str(dockerfile),
        "context": str(context),
        "target": target,
        "path": str(dockerfile),
        "line": line,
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
    for name, base in (
        ("filtered-embedding", embedding.IMAGE),
        ("scope-model", composition.OLLAMA_IMAGE),
    ):
        builds[name] = built(name, OLLAMA, OLLAMA.parent, name, base=base)
    builds["session-redis"] = built(
        "session-redis", REDIS, REDIS.parent, "session-redis"
    )
    builds["public-edge"] = built(
        "public-edge",
        builds["web-nginx"]["dockerfile"],
        target="runtime-base",
        base=source_bundle.NGINX_BASE,
    )
    if set(builds) != {
        name
        for name, workload in workloads.items()
        if "image" not in workload and "imageKey" not in workload
    }:
        raise ValueError("Chart workloads and built image recipes differ")
    builds["resource-extractor"] = built("resource-extractor", EXTRACTOR)

    images = {
        pin: pinned(name, pin, CHART, "  image:")
        for name, pin in chart_pins(workloads).items()
    }
    images[APPROVED_OPENSEARCH_BASE] = pinned(
        "opensearch-base", APPROVED_OPENSEARCH_BASE, OPENSEARCH, "ARG "
    )
    builds["reranker-base"] = built(
        "reranker-base",
        builds["reranker"]["dockerfile"],
        target="runtime-base",
        base=source_bundle.RERANKER_BASE,
    )
    # Compose is retained for rollback through #710 AC-5.
    builds["compose-redis"] = built(
        "compose-redis",
        REDIS,
        REDIS.parent,
        "compose-redis",
        base=session_store.REDIS_IMAGE,
    )
    return [
        *builds.values(),
        *images.values(),
        *auxiliary_pins(),
    ]


if __name__ == "__main__":
    print(json.dumps(inventory(), separators=(",", ":")))
