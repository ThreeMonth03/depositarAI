"""Identify a built image by everything that its build reads.

Builds with equal recipes give interchangeable images, so a registry needs
only one image for each recipe. The recipe leaves out one value:
``SOURCE_REVISION`` records the commit that built the image, and including it
would give every commit a new recipe.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from depositarai.operations import dockerfile, image_recipes
from depositarai.operations.shared.digests import canonical_json_sha256

LABEL = "io.depositar.ai.recipe"


def build_files(recipe: Mapping[str, Any]):
    """Name the Dockerfile, the ignore file and the inputs of a build."""
    return {recipe["dockerfile"], recipe["ignore"], *recipe["inputs"]}


def source_sha256(paths: Iterable[str]):
    """Hash paths, modes and contents exactly as a release source plan does."""
    source_map = {}
    for path in sorted(paths):
        file = dockerfile.ROOT / path
        raw = file.read_bytes()
        source_map[path] = {
            "mode": "100755" if file.stat().st_mode & 0o100 else "100644",
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    return canonical_json_sha256(source_map)


def published_recipes():
    """Return the recipe hash of each image that we build and k3s runs."""
    bake = image_recipes.bake()
    recipes = image_recipes.reviewed_recipes()
    hashes = {}
    for name in bake["group"]["k3s"]["targets"]:
        # The stage, platform and build arguments come from Bake.
        build = {
            key: value
            for key, value in bake["target"][name].items()
            if key != "tags"
        }
        hashes[name] = canonical_json_sha256(
            {
                "build": build,
                "source_sha256": source_sha256(build_files(recipes[name])),
            }
        )
    return hashes
