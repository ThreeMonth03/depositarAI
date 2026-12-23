"""Check the Bake definition against the current image and context recipes."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from depositarai.operations import dockerfile, image_recipes
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json
from scripts.ci.images import image_python_lock
from scripts.ci.runner import ci_image

ROOT = repository_root()
BAKE = "deploy/docker/bake.json"
CHART = "deploy/k3s/chart/workloads.yaml"
SCAN_ONLY = {"resource-extractor", "reranker-base"}
# build-scan-image.sh checks the build context of each of these images.
CONTEXT_ROLES = ("reranker", "web", "web-nginx")
VARIABLES = {
    "SOURCE_REVISION": {"default": "development"},
    "IMAGE_TAG": {"default": "development"},
    "EXTRACTOR_SOURCE_SHA256": {"default": "development"},
    "CI_IMAGE_TAG": {"default": "depositarai-ci:development"},
}
TAG_REPOSITORIES = {
    "conversation-api": "depositar-search-conversation",
    "api-tests": "depositar-search-api",
    "web": "depositar-search-web",
    "reranker": "depositar-search-reranker",
    "web-nginx": "depositar-search-web-nginx",
    "opensearch-search": "depositar-opensearch-catalog",
    "filtered-embedding": "depositar-ollama-embedding",
    "scope-model": "depositar-ollama-gpu",
    "session-redis": "depositar-session-redis",
    "public-edge": "depositar-public-edge",
    "reranker-base": "depositarai-reranker-base",
}
TAG_TEMPLATES = {
    name: repository + ":${IMAGE_TAG}"
    for name, repository in TAG_REPOSITORIES.items()
} | {
    "resource-extractor": (
        "depositarai-resource-extractor:${EXTRACTOR_SOURCE_SHA256}"
    ),
    "ci": "${CI_IMAGE_TAG}",
}
PIN = re.compile(r"[^@\s]+@sha256:[0-9a-f]{64}")


def load(root: Path) -> dict:
    """Read the Bake file with duplicate-key detection at every level."""
    return strict_json((root / BAKE).read_bytes())


def chart_images(source: str) -> set[str]:
    """Return the image keys of the workloads without a pinned image."""
    keys = set()
    for name, workload in yaml.safe_load(source).items():
        if "image" not in workload:
            keys.add(workload.get("imageKey", name))
        elif "imageKey" in workload or not PIN.fullmatch(workload["image"]):
            raise ValueError(f"{name}: invalid chart image pin")
    return keys


def ignore_for(root: Path, context: str, filename: str) -> str | None:
    """Choose the Dockerfile-specific ignore before the context-root ignore."""
    specific = str(Path(context) / filename) + ".dockerignore"
    general = str(Path(context) / ".dockerignore")
    return next(
        (path for path in (specific, general) if (root / path).is_file()),
        None,
    )


@dataclass(frozen=True)
class Target:
    recipe: image_recipes.BuildRecipe
    context_export: bool = False

    def fields(self, name: str) -> dict:
        recipe = self.recipe
        path = Path(recipe.dockerfile).relative_to(recipe.context)
        document = {
            "context": recipe.context,
            "dockerfile": path.as_posix(),
            "platforms": [image_recipes.PLATFORM],
        }
        if recipe.target:
            document["target"] = recipe.target
        if self.context_export:
            document["output"] = ["type=cacheonly"]
        else:
            document["tags"] = [TAG_TEMPLATES[name]]
        if name in image_recipes.RECIPES or name == "api-tests":
            document["args"] = {"SOURCE_REVISION": "${SOURCE_REVISION}"}
        return document

    def ignore(self, name: str) -> str | None:
        if name == "ci":
            return ci_image.DOCKERIGNORE.as_posix()
        if self.recipe.context == ".":
            return self.recipe.dockerfile + ".dockerignore"
        return next(
            (p for p in self.recipe.inputs if p.endswith("/.dockerignore")),
            None,
        )


def check_fields(name: str, actual: object, expected: dict) -> None:
    # A closed schema excludes base args, named contexts and inherited inputs,
    # including overrides expressed as a tag or variable.
    if not isinstance(actual, dict) or actual.keys() != expected.keys():
        raise ValueError(f"{name}: unexpected or missing Bake target fields")
    for key, value in expected.items():
        if actual[key] != value:
            raise ValueError(f"{name}: Bake {key} differs from the recipe")


def check_opensearch(
    source: str, stages: tuple[dockerfile.Stage, ...]
) -> None:
    defaults = [
        instruction.arguments.partition("=")[2]
        for instruction in dockerfile.instructions(source)
        if instruction.command == "ARG"
        and instruction.arguments.startswith("OPENSEARCH_BASE_IMAGE=")
    ]
    if len(defaults) != 1 or not PIN.fullmatch(defaults[0]):
        raise ValueError("OpenSearch requires its pinned Dockerfile default")
    if stages[-1].image != "${OPENSEARCH_BASE_IMAGE}":
        raise ValueError("OpenSearch must use the Dockerfile ARG default")


def check_stages(
    root: Path, name: str, recipe: image_recipes.BuildRecipe
) -> int:
    source = (root / recipe.dockerfile).read_text(encoding="utf-8")
    stages = dockerfile.from_stages(source)
    selected = (
        [stage for stage in stages if stage.alias == recipe.target]
        if recipe.target
        else stages[-1:]
    )
    if len(selected) != 1:
        raise ValueError(f"{name}: Dockerfile stage is missing or ambiguous")
    if (
        name in {"web", "conversation-api"}
        and stages[-1].alias != recipe.target
    ):
        raise ValueError(
            f"{name}: selected stage differs from the caller default"
        )
    if name == "opensearch-search":
        check_opensearch(source, stages)
    return selected[0].line


def check_target(
    root: Path, name: str, actual: object, target: Target
) -> tuple[str, str, int]:
    fields = target.fields(name)
    check_fields(name, actual, fields)
    ignore = ignore_for(root, fields["context"], fields["dockerfile"])
    if ignore != target.ignore(name):
        raise ValueError(
            f"{name}: effective Docker ignore differs from recipe"
        )
    stage = check_stages(root, name, target.recipe)
    return fields["context"], target.recipe.dockerfile, stage


def check_groups(groups: object, expected: dict) -> None:
    if not isinstance(groups, dict) or groups.keys() != expected.keys():
        raise ValueError("Bake groups differ from the current image roles")
    for name, members in expected.items():
        entry = groups[name]
        if not isinstance(entry, dict) or entry.keys() != {"targets"}:
            raise ValueError(f"{name}: invalid Bake group")
        targets = entry["targets"]
        if not isinstance(targets, list) or sorted(targets) != sorted(members):
            raise ValueError(f"{name}: Bake group must list each role once")


def check_object(actual: object) -> None:
    if not isinstance(actual, dict) or actual.keys() != {
        "variable",
        "target",
        "group",
    }:
        raise ValueError(
            "Bake requires exactly variable, target and group maps"
        )
    if actual["variable"] != VARIABLES:
        raise ValueError("Bake variables differ from the reviewed defaults")


def validate(document: dict, root: Path = ROOT) -> int:
    """Return the target count after checking image and context lane parity."""
    check_object(document)
    # The container inventory projects every built row from BUILD_RECIPES.
    builds = dict(image_recipes.BUILD_RECIPES)
    k3s = chart_images((root / CHART).read_text(encoding="utf-8"))
    if k3s != builds.keys() - SCAN_ONLY:
        raise ValueError(
            "chart image keys differ from the built scan inventory"
        )

    api = builds["conversation-api"]
    builds["web"] = builds["web"]._replace(target="web")
    images = {
        **builds,
        "api-tests": api._replace(target="tests"),
        "ci": image_recipes.BuildRecipe(ci_image.DOCKERFILE.as_posix()),
    }
    targets = {name: Target(recipe) for name, recipe in images.items()}
    targets.update(
        (
            f"{name}-context",
            Target(recipe._replace(target="context-inventory"), True),
        )
        for name, recipe in {
            "api": api,
            **{role: builds[role] for role in CONTEXT_ROLES},
        }.items()
    )
    actual = document["target"]
    if not isinstance(actual, dict) or actual.keys() != targets.keys():
        raise ValueError(
            "Bake target IDs differ from the image and context lanes"
        )
    coordinates = {
        check_target(root, name, actual[name], expected)
        for name, expected in targets.items()
    }
    if len(coordinates) != len(targets):
        raise ValueError("Bake targets overlap on an effective build stage")
    check_groups(
        document["group"],
        {
            "release": image_recipes.RECIPES.keys(),
            "k3s": k3s,
            "scan": builds.keys(),
            "check": images.keys(),
            "python-lock": image_python_lock.BUILD_PROFILES,
        },
    )
    return len(targets)


def main() -> int:
    try:
        count = validate(load(ROOT))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"Bake parity: {error}", file=sys.stderr)
        return 1
    print(f"Bake parity: {count} targets match the current recipes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
