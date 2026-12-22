"""Approved image build coordinates and inputs shared by CI and releases."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from typing import NamedTuple

from search.operations import dockerfile

PLATFORM = "linux/amd64"
RECIPE_PATH = "search/operations/image_recipes.py"
APISIX_IMAGE = (
    "apache/apisix:3.21.0-debian@sha256:"
    "1741a8e1186e5c39ea10e6b4fb3e682534d1705efb8328195de5b41ad0657380"
)
ANUBIS_IMAGE = (
    "ghcr.io/techarohq/anubis:v1.29.0@sha256:"
    "cb7de96564da9b3f9de363af9f931ac7cb4cbc02243befc58387e31745b96e27"
)
# One named file, or "*.type" for the files of one type in one directory. Only
# the exclusion of test files covers every directory.
CONTEXT_RULE = re.compile(
    r"!?(?:(?!\.\.?/)[.a-zA-Z0-9_-]+/)+"
    r"(?:(?!\.\.?$)[.a-zA-Z0-9_-]+|\*(?:\.[a-zA-Z0-9_-]+)+)"
    r"|\*\*/(?:test_\*\.py|\*\.(?:spec|test)\.\*)"
)


def __getattr__(name):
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


OS_INSTALLER = "scripts/ci/install-os-packages.sh"
OS_PACKAGE_DIR = "scripts/ci/os-packages/"


# Each Dockerfile's ignore file owns the image's file set. It admits whole
# packages with one pattern per file type and other files by name.
RECIPES = {
    "conversation-api": {
        "dockerfile": "deploy/docker/api/Dockerfile",
        "base_stages": (
            ("uv-base", "ghcr.io/astral-sh/uv"),
            ("python-base", "python"),
        ),
    },
    "web": {
        "dockerfile": "deploy/docker/web/Dockerfile",
        "base_stages": (
            ("uv-base", "ghcr.io/astral-sh/uv"),
            ("web-python-base", "python"),
        ),
    },
    "reranker": {
        "dockerfile": "deploy/docker/reranker/Dockerfile",
        "base_stages": (
            ("uv-base", "ghcr.io/astral-sh/uv"),
            ("runtime-base", "pytorch/pytorch"),
        ),
    },
    "web-nginx": {
        "dockerfile": "deploy/docker/web-nginx/Dockerfile",
        "base_stages": (
            ("node-base", "node"),
            ("runtime-base", "nginx"),
        ),
    },
}


class BuildRecipe(NamedTuple):
    dockerfile: str
    context: str = "."
    target: str = ""
    base_stage: str = ""
    inputs: tuple[str, ...] = ()


BUILD_RECIPES = {
    name: BuildRecipe(
        recipe["dockerfile"],
        target="production" if name == "conversation-api" else "",
        base_stage=recipe["base_stages"][-1][0],
    )
    for name, recipe in RECIPES.items()
}
BUILD_RECIPES.update(
    {
        "opensearch-search": BuildRecipe(
            "deploy/docker/opensearch/Dockerfile",
            "deploy/docker/opensearch",
            inputs=(
                "deploy/docker/opensearch/.dockerignore",
                "deploy/docker/opensearch/opensearch_healthcheck.py",
            ),
        ),
        "filtered-embedding": BuildRecipe(
            "deploy/docker/ollama/Dockerfile",
            target="filtered-embedding",
            base_stage="filtered-embedding-base",
            inputs=(OS_INSTALLER, OS_PACKAGE_DIR + "noble.packages"),
        ),
        "scope-model": BuildRecipe(
            "deploy/docker/ollama/Dockerfile",
            target="scope-model",
            base_stage="scope-model-base",
            inputs=(OS_INSTALLER, OS_PACKAGE_DIR + "noble.packages"),
        ),
        "session-redis": BuildRecipe(
            "deploy/docker/redis/Dockerfile",
            target="session-redis",
            base_stage="redis-base",
            inputs=(OS_INSTALLER, OS_PACKAGE_DIR + "alpine.packages"),
        ),
        "public-edge": BuildRecipe(
            RECIPES["web-nginx"]["dockerfile"],
            target="runtime-base",
            base_stage="runtime-base",
            inputs=(OS_INSTALLER, OS_PACKAGE_DIR + "alpine.packages"),
        ),
        "resource-extractor": BuildRecipe(
            "deploy/docker/extractor/Dockerfile",
            base_stage="temurin-base",
            inputs=(
                "deploy/docker/extractor/Main.java",
                "deploy/docker/extractor/log4j2.xml",
                "deploy/docker/extractor/install-jars.sh",
                "deploy/docker/extractor/jars.lock",
            ),
        ),
        "reranker-base": BuildRecipe(
            RECIPES["reranker"]["dockerfile"],
            target="runtime-base",
            base_stage="runtime-base",
            inputs=(OS_INSTALLER, OS_PACKAGE_DIR + "noble.packages"),
        ),
    }
)


class ImageRecipeError(ValueError):
    """A reviewed build context inventory could not be resolved."""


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


def _context_rules(raw):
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


def _context_files(rules, tracked):
    """Apply the rules in order; the last match decides, as in Docker."""
    names = defaultdict(list)
    for path in tracked:
        directory, _, name = path.rpartition("/")
        names[directory].append(name)
    selected = set()
    for admitted, pattern in rules:
        directory, _, name = pattern.rpartition("/")
        directories = names if directory == "**" else (directory,)
        matched = {
            parent + "/" + candidate
            for parent in directories
            for candidate in fnmatch.filter(names[parent], name)
        }
        if admitted and not matched:
            raise ImageRecipeError("copy_closure_incomplete")
        selected = selected | matched if admitted else selected - matched
    return frozenset(selected)


def _check_listed_inputs(recipe, tracked):
    """Refuse a file that an old recipe's patterns admit but it omits."""
    for path in tracked:
        if path not in recipe["inputs"] and any(
            path.count("/") == pattern.count("/")
            and fnmatch.fnmatchcase(path, pattern)
            for pattern in recipe["patterns"]
        ):
            raise ImageRecipeError("unreviewed_copy_input")


def _resolve_recipe(recipe, read_source, tracked):
    path = recipe["dockerfile"]
    ignore = path + ".dockerignore"
    raw = read_source(path)
    raw_ignore = read_source(ignore)
    digests = {
        path: hashlib.sha256(raw).hexdigest(),
        ignore: hashlib.sha256(raw_ignore).hexdigest(),
    }
    # Honor the byte pins and input lists in historical recipe revisions.
    for file, key in (
        (path, "dockerfile_sha256"),
        (ignore, "dockerignore_sha256"),
    ):
        if key in recipe and digests[file] != recipe[key]:
            raise ImageRecipeError("recipe_unreviewed")
    if "inputs" in recipe:
        _check_listed_inputs(recipe, tracked)
    else:
        rules = _context_rules(raw_ignore)
        recipe = {
            **recipe,
            "inputs": _context_files(rules, tracked),
            "patterns": tuple(
                pattern
                for admitted, pattern in rules
                if admitted and "*" in pattern
            ),
        }
    if "base_stages" in recipe:
        recipe = {**recipe, "bases": _reviewed_bases(raw, recipe)}
    return {**recipe, "recipe_digests": digests}


def _reviewed_bases(raw, recipe):
    try:
        source = raw.decode("utf-8")
        stages = dockerfile.external_stages(source)
        dockerfile.check_run_mount_sources(source)
        dockerfile.check_copy_sources(source, recipe["inputs"])
    except ValueError:
        raise ImageRecipeError("recipe_unreviewed") from None
    identities = tuple(
        (stage.alias, stage.image.rsplit(":", 2)[0]) for stage in stages
    )
    if identities != recipe["base_stages"]:
        raise ImageRecipeError("recipe_bases_changed")
    return tuple(stage.image for stage in stages)


def _checkout_source(path):
    return (dockerfile.ROOT / path).read_bytes()


def reviewed_recipes(recipes=None, *, read_source=None, tracked=None):
    """Resolve recipe inputs and verify the Dockerfile against its policy.

    The checkout supplies the sources and tracked paths by default. A caller
    planning another revision passes both from that revision's Git tree.
    """
    if recipes is None:
        recipes = RECIPES
    if read_source is None:
        read_source = _checkout_source
    if tracked is None:
        tracked = tracked_files()
    return {
        name: _resolve_recipe(recipe, read_source, tracked)
        for name, recipe in recipes.items()
    }


def main():
    """Print the approved builder coordinates for a named image."""
    if len(sys.argv) != 2 or sys.argv[1] not in BUILD_RECIPES:
        raise SystemExit("Supply a reviewed image name")
    recipe = BUILD_RECIPES[sys.argv[1]]
    print(
        json.dumps(
            {
                "platform": PLATFORM,
                "dockerfile": recipe.dockerfile,
                "context": recipe.context,
                "target": recipe.target,
            }
        )
    )


if __name__ == "__main__":
    main()
