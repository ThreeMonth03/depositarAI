"""Read what each image is built from, for the checks and the releases.

deploy/docker/bake.json lists the images. The ignore file beside each
Dockerfile says which files the build may read.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from depositarai.operations import dockerfile
from depositarai.serialization import strict_json

BAKE = "deploy/docker/bake.json"
PLATFORM = "linux/amd64"
APISIX_IMAGE = (
    "apache/apisix:3.21.0-ubuntu@sha256:"
    "398ded33cde36b60ca7f5dd58e8d8132b41afffaf7ac4bb72db8491fc316fe55"
)
ANUBIS_IMAGE = (
    "ghcr.io/techarohq/anubis:v1.29.0@sha256:"
    "cb7de96564da9b3f9de363af9f931ac7cb4cbc02243befc58387e31745b96e27"
)
# One named file, or "*.type" for the files of one type in one directory. Only
# the exclusion of test files covers every directory. Of the files beside the
# directories, an image gets only our licence.
CONTEXT_RULE = re.compile(
    r"!?(?:src/depositarai/words/\*/|(?:(?!\.\.?/)[.a-zA-Z0-9_-]+/)+)"
    r"(?:(?!\.\.?$)[.a-zA-Z0-9_-]+|\*(?:\.[a-zA-Z0-9_-]+)+)"
    r"|!LICENSE|\*\*/(?:test_\*\.py|\*\.(?:spec|test)\.\*)"
)


def __getattr__(name: str):
    """Resolve existing pin attributes on access so imports stay IO-free."""
    if name == "PYTHON_BASE":
        return dockerfile.base("deploy/docker/api/Dockerfile", "python-base")
    if name == "REDIS_BASE":
        return dockerfile.base("deploy/docker/redis/Dockerfile", "redis-base")
    if name == "NGINX_BASE":
        return dockerfile.base(
            "deploy/docker/web-nginx/Dockerfile", "runtime-base"
        )
    raise AttributeError(name)


# Bake also builds these two images, but only the checks use them.
TEST_IMAGES = {"api-tests", "ci"}

# The images from outside that a Dockerfile starts from. Another name or
# another repository needs a review here, a new digest doesn't.
BASE_STAGES = {
    "conversation-api": (
        ("uv-base", "ghcr.io/astral-sh/uv"),
        ("python-base", "python"),
    ),
    "web": (
        ("uv-base", "ghcr.io/astral-sh/uv"),
        ("web-python-base", "python"),
    ),
    "reranker": (
        ("uv-base", "ghcr.io/astral-sh/uv"),
        ("runtime-base", "pytorch/pytorch"),
    ),
    "web-nginx": (("node-base", "node"), ("runtime-base", "nginx")),
}

# What these images read, because their ignore files don't tell it. The first
# two end at an early stage of a Dockerfile. The other two have a build context
# or an ignore file of another form.
OS_INSTALLER = "scripts/ci/install/install-os-packages.sh"
NAMED_INPUTS = {
    "public-edge": (
        OS_INSTALLER,
        "scripts/ci/install/os-packages/alpine.packages",
    ),
    "reranker-base": (
        OS_INSTALLER,
        "scripts/ci/install/os-packages/noble.packages",
    ),
    "opensearch-search": (
        "deploy/docker/opensearch/opensearch_healthcheck.py",
    ),
    "resource-extractor": (
        "deploy/docker/extractor/Main.java",
        "deploy/docker/extractor/Service.java",
        "deploy/docker/extractor/log4j2.xml",
        "deploy/docker/extractor/install-jars.sh",
        "deploy/docker/extractor/jars.lock",
        "deploy/docker/extractor/slf4j-api-LICENSE",
    ),
}


class ImageRecipeError(ValueError):
    """A reviewed build context inventory could not be resolved."""


def bake():
    """Read the list of the builds, and refuse a name that stands twice."""
    return strict_json((dockerfile.ROOT / BAKE).read_bytes())


def images():
    """Return the Bake target of each image that we ship and scan."""
    return {
        name: target
        for name, target in bake()["target"].items()
        if name not in TEST_IMAGES and not name.endswith("-context")
    }


def tracked_files():
    """List the checkout's Git index, which leaves out untracked files."""
    try:
        listing = subprocess.run(
            ["git", "-C", str(dockerfile.ROOT), "ls-files", "-z"],
            check=True,
            capture_output=True,
            timeout=15,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise ImageRecipeError("tree_unavailable") from None
    return os.fsdecode(listing).split("\0")[:-1]


def _context_rules(raw: bytes):
    """Read a deny-all ignore file as ordered (admitted, pattern) rules.

    A rule names one file, or every file of one type in one directory. New
    packages therefore stay out of an image until its ignore file names them.
    """
    try:
        lines = [
            line
            for line in raw.decode("ascii").split("\n")
            if line and not line.startswith("#")
        ]
    except (AttributeError, UnicodeError):
        raise ImageRecipeError("inventory_invalid") from None
    if (
        lines[:1] != ["**"]
        or len(lines) == 1
        or len(set(lines)) != len(lines)
        or not all(CONTEXT_RULE.fullmatch(line) for line in lines[1:])
    ):
        raise ImageRecipeError("inventory_invalid")
    return [
        (line.startswith("!"), line.removeprefix("!")) for line in lines[1:]
    ]


def _context_files(rules: Sequence[tuple[bool, str]], tracked: Sequence[str]):
    """Apply the rules in order; the last match decides, as in Docker."""
    names = defaultdict(list)
    for path in tracked:
        directory, _, name = path.rpartition("/")
        names[directory].append(name)
    selected = set()
    for admitted, pattern in rules:
        directory, _, name = pattern.rpartition("/")
        directories = (directory,)
        if directory == "**":
            directories = names
        elif directory == "src/depositarai/words/*":
            directories = (
                parent
                for parent in names
                if parent.rpartition("/")[0] == "src/depositarai/words"
            )
        matched = {
            f"{parent}/{candidate}".removeprefix("/")
            for parent in directories
            for candidate in fnmatch.filter(names[parent], name)
        }
        if admitted and not matched:
            raise ImageRecipeError(f"copy_closure_incomplete: no {pattern}")
        selected = selected | matched if admitted else selected - matched
    return frozenset(selected)


def _check_stages(name: str, source: str, inputs: Collection[str]):
    try:
        stages = dockerfile.external_stages(source)
        dockerfile.check_run_mount_sources(source)
        dockerfile.check_copy_sources(source, inputs)
    except ValueError as error:
        raise ImageRecipeError(f"recipe_unreviewed: {error}") from None
    bases = tuple(
        (stage.alias, stage.image.rsplit(":", 2)[0]) for stage in stages
    )
    if bases != BASE_STAGES.get(name, bases):
        raise ImageRecipeError(
            f"recipe_bases_changed: the Dockerfile starts from {bases}, "
            "but BASE_STAGES in image_recipes.py names others"
        )


def _resolve_recipe(
    name: str, target: Mapping[str, Any], tracked: Sequence[str]
):
    folder = "" if target["context"] == "." else target["context"] + "/"
    path = folder + target["dockerfile"]
    # Docker takes the ignore file of the Dockerfile before the general one.
    for ignore in (path + ".dockerignore", folder + ".dockerignore"):
        if (dockerfile.ROOT / ignore).is_file():
            break
    else:
        raise ImageRecipeError(f"{path}.dockerignore is missing")
    recipe = {
        "dockerfile": path,
        "ignore": ignore,
        "target": target.get("target", ""),
        "patterns": (),
    }
    if name in NAMED_INPUTS:
        return {**recipe, "inputs": frozenset(NAMED_INPUTS[name])}
    rules = _context_rules((dockerfile.ROOT / ignore).read_bytes())
    inputs = _context_files(rules, tracked)
    source = (dockerfile.ROOT / path).read_text(encoding="utf-8")
    _check_stages(name, source, inputs)
    return {
        **recipe,
        "inputs": inputs,
        "patterns": tuple(
            pattern
            for admitted, pattern in rules
            if admitted and "*" in pattern
        ),
    }


def reviewed_recipes():
    """List the inputs of each image and check its Dockerfile stages."""
    tracked = tracked_files()
    recipes = {}
    for name, target in images().items():
        try:
            recipes[name] = _resolve_recipe(name, target, tracked)
        except ImageRecipeError as error:
            raise ImageRecipeError(f"Image {name}: {error}") from None
    return recipes
