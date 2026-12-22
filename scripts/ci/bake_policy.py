"""Check the Bake definition against the current image and context recipes."""

from __future__ import annotations

import json
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

from scripts.ci import ci_image, image_python_lock
from search.operations import dockerfile, image_recipes
from search.operations.shared.paths import repository_root

ROOT = repository_root()
BAKE = "deploy/docker/bake.json"
CHART = "deploy/k3s/chart/workloads.yaml"
SCAN_WORKFLOW = ".github/workflows/container-images.yml"
SCAN_ONLY = {"resource-extractor", "reranker-base"}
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
NAME = r"[a-z][a-z0-9-]*"
WORKLOAD = re.compile(rf"({NAME}):(?: +&([\w-]+))? *(?:#.*)?")
IMAGE_FIELD = re.compile(r" {2}(image|imageKey|<<):\s*(\S+) *(?:#.*)?")
PIN = re.compile(r"[^@\s]+@sha256:[0-9a-f]{64}")
REGISTRY_BUILD = "python3 -B scripts/ci/registry.py build"


def unique_object(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Bake JSON contains a duplicate key")
    return result


def load(root: Path) -> dict:
    """Read the Bake file with duplicate-key detection at every level."""
    return json.loads(
        (root / BAKE).read_text(encoding="utf-8"),
        object_pairs_hook=unique_object,
    )


def _add_workload_image_field(name: str, fields: dict, line: str) -> None:
    match = IMAGE_FIELD.fullmatch(line)
    if match is None or match[1] in fields:
        raise ValueError(f"{name}: invalid chart image field")
    fields[match[1]] = match[2]


def workload_fields(source: str):
    """Read image fields from the chart's block-style workload mapping."""
    name, anchor = "", None
    fields = {}
    for line in source.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            if name:
                yield name, anchor, fields
            match = WORKLOAD.fullmatch(line)
            if match is None:
                raise ValueError("unsupported chart workload declaration")
            name, anchor = match.groups()
            fields = {}
        elif line.startswith(("  image:", "  imageKey:", "  <<:")):
            _add_workload_image_field(name, fields, line)
    if name:
        yield name, anchor, fields


def chart_image_key(name: str, fields: dict) -> str | None:
    if "image" in fields:
        if "imageKey" in fields or not PIN.fullmatch(fields["image"]):
            raise ValueError(f"{name}: invalid chart image pin")
        return None
    key = fields.get("imageKey", name)
    if not re.fullmatch(NAME, key):
        raise ValueError(f"{name}: invalid chart image key")
    return key


def chart_images(source: str) -> set[str]:
    """Resolve shared chart image keys and exclude pinned registry pulls."""
    keys = set()
    workloads = set()
    anchors = {}
    for name, anchor, fields in workload_fields(source):
        if name in workloads or (anchor and "*" + anchor in anchors):
            raise ValueError(f"{name}: duplicate chart workload or anchor")
        workloads.add(name)
        if merge := fields.pop("<<", None):
            if merge not in anchors:
                raise ValueError(f"{name}: unsupported chart merge")
            fields = anchors[merge] | fields
        if anchor:
            anchors["*" + anchor] = fields
        if (key := chart_image_key(name, fields)) is not None:
            keys.add(key)
    return keys


def read_script(root: Path, script: str) -> str:
    return (root / "scripts/ci" / script).read_text(encoding="utf-8")


def commands(source: str, prefix: str) -> list[list[str]]:
    """Read the simple argv lines used by the current CI build scripts."""
    rows = source.replace("\\\n", " ").splitlines()
    return [shlex.split(row) for row in rows if row.startswith(prefix + " ")]


def option(argv: list[str], flag: str, default: str = "") -> str:
    count = argv.count(flag)
    if not count:
        return default
    if count != 1 or argv.index(flag) == len(argv) - 1:
        raise ValueError(f"invalid {flag} in the current CI recipe")
    return argv[argv.index(flag) + 1]


def api_tests_stage(root: Path, recipe: image_recipes.BuildRecipe) -> str:
    runtime, tests = commands(
        read_script(root, "verify-api-images.sh"), REGISTRY_BUILD
    )
    (cache,) = commands(
        read_script(root, "export-api-cache.sh"), REGISTRY_BUILD
    )
    for argv in (runtime, tests, cache):
        if (
            option(argv, "-f") != recipe.dockerfile
            or argv[-1] != recipe.context
        ):
            raise ValueError("CI API build coordinates differ from the recipe")
        platform = option(argv, "--platform", image_recipes.PLATFORM)
        if platform != image_recipes.PLATFORM:
            raise ValueError("CI API build platform differs from the recipe")
    stage = option(tests, "--target")
    if not stage or option(cache, "--target") != stage:
        raise ValueError("CI API test and cache stages differ")
    if option(runtime, "--target", recipe.target) != recipe.target:
        raise ValueError("CI API runtime stage differs from the recipe")
    for argv, name in ((tests, "api-tests"), (runtime, "conversation-api")):
        if option(argv, "-t") != TAG_REPOSITORIES[name] + ":ci":
            raise ValueError(f"{name}: CI API image tag changed")
    return stage


def matrix_build(root: Path, script: str) -> tuple[str, list[str]]:
    source = read_script(root, script)
    (argv,) = commands(source, REGISTRY_BUILD)
    if option(argv, "--platform") != "$IMAGE_PLATFORM" or argv[-3:] != [
        "-f",
        "$DOCKERFILE",
        "$BUILD_CONTEXT",
    ]:
        raise ValueError(f"{script}: changed matrix recipe inputs")
    return source, argv


def scan_context_roles(root: Path) -> list[str]:
    # Read only the selector attached to the scan-context manifest call.
    source = (root / SCAN_WORKFLOW).read_text(encoding="utf-8")
    (expression,) = re.findall(
        r"(?m)^ +if: (.+)\n +run: bash scripts/ci/ci\.sh scan-context$",
        source,
    )
    roles = []
    for clause in expression.split("||"):
        match = re.fullmatch(rf"matrix\.name == '({NAME})'", clause.strip())
        if match is None:
            raise ValueError(
                "scan-context uses an unsupported matrix selector"
            )
        roles.append(match[1])
    return roles


def context_recipes(root: Path, builds: dict) -> dict:
    (api,) = commands(
        read_script(root, "check-api-context.sh"), "docker buildx build"
    )
    _, scan = matrix_build(root, "check-scan-context.sh")
    if option(api, "--platform") != "$platform" or api[-3:] != [
        "-f",
        "$dockerfile",
        "$context",
    ]:
        raise ValueError("check-api-context.sh: changed recipe inputs")
    recipes = {
        "api-context": builds["conversation-api"]._replace(
            target=option(api, "--target")
        ),
        **{
            f"{role}-context": builds[role]._replace(
                target=option(scan, "--target")
            )
            for role in scan_context_roles(root)
        },
    }
    if any(not recipe.target for recipe in recipes.values()):
        raise ValueError("CI context export requires an explicit stage")
    return recipes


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
    scan_source, _ = matrix_build(root, "build-scan-image.sh")
    if 'options+=(--target "$BUILD_TARGET")' not in scan_source:
        raise ValueError("build-scan-image.sh: changed stage source")

    # The container inventory projects every built row from BUILD_RECIPES.
    builds = dict(image_recipes.BUILD_RECIPES)
    k3s = chart_images((root / CHART).read_text(encoding="utf-8"))
    if k3s != builds.keys() - SCAN_ONLY:
        raise ValueError(
            "chart image keys differ from the built scan inventory"
        )

    api = builds["conversation-api"]
    tests_stage = api_tests_stage(root, api)
    builds["web"] = builds["web"]._replace(target="web")
    images = {
        **builds,
        "api-tests": api._replace(target=tests_stage),
        "ci": image_recipes.BuildRecipe(ci_image.DOCKERFILE.as_posix()),
    }
    targets = {name: Target(recipe) for name, recipe in images.items()}
    targets.update(
        (name, Target(recipe, context_export=True))
        for name, recipe in context_recipes(root, builds).items()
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
