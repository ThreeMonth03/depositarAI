"""Approved image build coordinates and inputs shared by CI and releases."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

from search.operations import dockerfile

PLATFORM = "linux/amd64"
BAKE = Path("deploy/docker/bake.json")
RECIPE_VARIABLE = "RECIPE_IDENTITIES"
RECIPE_LABEL = "io.depositar.ai.recipe"
RECIPE_PATH = "search/operations/image_recipes.py"
APISIX_IMAGE = (
    "apache/apisix:3.21.0-debian@sha256:"
    "1741a8e1186e5c39ea10e6b4fb3e682534d1705efb8328195de5b41ad0657380"
)
ANUBIS_IMAGE = (
    "ghcr.io/techarohq/anubis:v1.29.0@sha256:"
    "cb7de96564da9b3f9de363af9f931ac7cb4cbc02243befc58387e31745b96e27"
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


def _paths(prefix, names):
    return frozenset(prefix + name for name in names.split())


COMMON = _paths(
    "search/",
    "__init__.py serialization.py secrets.py transport/__init__.py "
    "transport/http.py transport/version.py transport/concurrency.py "
    "model_policy.py scope.py eligibility.py",
)
HTTP = _paths(
    "search/http/",
    "__init__.py abuse.py app_events.py application.py body.py responses.py "
    "settings.py views.py",
)
CATALOG_QUERY = _paths(
    "search/catalog/",
    "__init__.py errors.py formats.py policy.py query.py resources.py",
)
CATALOG_RETRIEVAL = _paths(
    "search/catalog/",
    "bundle.py codec.py embedding.py geometry_limits.py index_name.py "
    "metadata.py regions.py spatial.py",
)
AREA_TABLES = _paths(
    "search/catalog/geo_data/",
    "areas.json regions.json boundaries-0.json.gz.b85",
)
API = (
    _paths(
        "search/api/",
        "__init__.py worker.py",
    )
    | _paths(
        "search/api/conversation/",
        "__init__.py app.py calendar.py calendar_cache.py calendar_eras.py "
        "calendar_masking.py calendar_ranges.py catalog_answers.py "
        "catalog_edits.py choice_grounding.py civil_dates.py commit.py "
        "condition_edits.py condition_limits.py cues.py decisions.py "
        "disclosure.py engine.py "
        "english_regions.py "
        "extract.py file_edits.py file_grounding.py mention_edits.py "
        "mention_read.py mention_slots.py notice_codes.py "
        "notices.py periods.py place_names.py places.py planner_models.py "
        "planner_schema.py "
        "propose.py public_replies.py rules.py territory_names.py "
        "time.py translation.py turn_replies.py wire_types.py worker.py",
    )
    | _paths(
        "search/api/conversation/check/",
        "__init__.py action.py evidence.py file_polarity.py files.py "
        "format_members.py language.py language_cues.py place.py "
        "time.py time_cues.py topic.py",
    )
    | _paths(
        "search/api/conversation/execute/",
        "__init__.py resources.py search.py shown_record.py",
    )
    | _paths(
        "search/api/conversation/overview/",
        "__init__.py evidence.py reply.py sentences.py",
    )
    | _paths(
        "search/api/retrieval/",
        "__init__.py engine.py index.py metadata.py pipeline.py query.py "
        "ranking.py results.py schemas.py worker.py",
    )
    | _paths(
        "search/api/shared/",
        "__init__.py admission.py backend.py backend_contract.py catalog.py "
        "catalog_limits.py config.py dates.py "
        "identifiers.py middleware.py model_slots.py model_transport.py "
        "peers.py readiness.py schemas.py stages.py stage_contract.py",
    )
)
PLANNING = _paths(
    "search/planning/",
    "__init__.py clock.py conditions.py contract.py index_filters.py model.py "
    "predicates.py",
)
RERANKER_PY = _paths(
    "search/reranker/", "__init__.py contract.py model.py server.py"
)
API_PATTERNS = (
    "search/http/*.py",
    "search/transport/*.py",
    "search/api/*.py",
    "search/api/conversation/*.py",
    "search/api/conversation/check/*.py",
    "search/api/conversation/execute/*.py",
    "search/api/conversation/overview/*.py",
    "search/api/retrieval/*.py",
    "search/api/shared/*.py",
    "search/planning/*.py",
    "search/reranker/*.py",
)

OS_INSTALLER = "scripts/ci/install-os-packages.sh"
OS_PACKAGE_DIR = "scripts/ci/os-packages/"
CI_DOCKERFILE = Path("deploy/docker/ci/Dockerfile")
CI_TOOLS = Path("scripts/ci/tools.env")
CI_PACKAGES = Path(OS_PACKAGE_DIR + "noble.packages")


# The reviewed closure includes the COPY inputs and pinned bases.
RECIPES = {
    "conversation-api": {
        "dockerfile": "deploy/docker/api/Dockerfile",
        # The API ignore has broad patterns; its exact semantics are reviewed.
        "dockerignore_sha256": "f5d824f0a34e7ff194d37d9c44ac41cc"
        "93d9f9de8540524f816ad019b45c10d0",
        "base_stages": (
            ("uv-base", "ghcr.io/astral-sh/uv"),
            ("python-base", "python"),
        ),
        "inputs": COMMON
        | HTTP
        | CATALOG_QUERY
        | CATALOG_RETRIEVAL
        | AREA_TABLES
        | {"search/catalog/region_data/places.tsv"}
        | API
        | PLANNING
        | RERANKER_PY
        | {
            "dependencies/pyproject.toml",
            "dependencies/uv.lock",
            "scripts/ci/install_python_profile.py",
            "search/operations/__init__.py",
            "search/operations/shared/__init__.py",
            "search/operations/shared/runtime_probe.py",
            "search/request_policy.py",
            OS_INSTALLER,
            "scripts/ci/os-packages/bookworm.packages",
        },
        "patterns": API_PATTERNS,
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


def inventory_paths(raw):
    """Read a deny-all inventory containing only literal file exceptions."""
    try:
        patterns = [
            line
            for line in raw.decode("ascii").split("\n")
            if line and not line.startswith("#")
        ]
    except (AttributeError, UnicodeError):
        raise ImageRecipeError("inventory_invalid") from None
    if not patterns or patterns[0] != "**":
        raise ImageRecipeError("inventory_invalid")
    paths = set()
    for pattern in patterns[1:]:
        if (
            re.fullmatch(r"!(?:[.a-zA-Z0-9_-]+/)+[.a-zA-Z0-9_-]+", pattern)
            is None
        ):
            raise ImageRecipeError("inventory_invalid")
        path = pattern[1:]
        if len(path) > 255 or any(
            part in {".", ".."} for part in path.split("/")
        ):
            raise ImageRecipeError("path_invalid")
        paths.add(path)
    if not paths or len(paths) != len(patterns) - 1:
        raise ImageRecipeError("inventory_invalid")
    return frozenset(paths)


def _resolve_recipe(recipe, read_source):
    path = recipe["dockerfile"]
    ignore = path + ".dockerignore"
    raw = read_source(path)
    raw_ignore = read_source(ignore)
    digests = {
        path: hashlib.sha256(raw).hexdigest(),
        ignore: hashlib.sha256(raw_ignore).hexdigest(),
    }
    # Honor the Dockerfile byte pins in historical recipe revisions.
    for file, key in (
        (path, "dockerfile_sha256"),
        (ignore, "dockerignore_sha256"),
    ):
        if key in recipe and digests[file] != recipe[key]:
            raise ImageRecipeError("recipe_unreviewed")
    if "inputs" not in recipe:
        recipe = {
            **recipe,
            "inputs": inventory_paths(raw_ignore),
            "patterns": (),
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


def reviewed_recipes(recipes=None, *, read_source=None):
    """Resolve recipe inputs and verify the Dockerfile against its policy."""
    if recipes is None:
        recipes = RECIPES
    if read_source is None:
        read_source = _checkout_source
    return {
        name: _resolve_recipe(recipe, read_source)
        for name, recipe in recipes.items()
    }


def ci_image_inputs(root):
    """List the CI image's Dockerfile and reviewed bootstrap inputs."""
    return (
        CI_DOCKERFILE,
        CI_DOCKERFILE.with_suffix(".dockerignore"),
        CI_TOOLS,
        CI_PACKAGES,
        *(
            path.relative_to(root)
            for path in root.glob("scripts/ci/install-*.sh")
        ),
    )


def _bake_inputs(root, name, docker_path, read_source):
    if name == "ci":
        return ci_image_inputs(root)
    role = "conversation-api" if name == "api-tests" else name
    if role in RECIPES:
        recipe = RECIPES[role]
        if "inputs" in recipe:
            return recipe["inputs"]
        return inventory_paths(
            read_source(root / (str(docker_path) + ".dockerignore"))
        )
    return BUILD_RECIPES[role].inputs


def recipe_identity(root, document, name, *, read_source=None):
    """Hash one Bake target's files and reviewed build settings."""
    read_source = read_source or Path.read_bytes
    target = document["target"][name]
    docker_path = Path(target["context"]) / target["dockerfile"]
    build = {key: value for key, value in target.items() if key != "labels"}
    defaults = {
        key: document["variable"][key]
        for key in re.findall(r"\$\{([A-Z0-9_]+)\}", json.dumps(build))
    }
    inputs = _bake_inputs(root, name, docker_path, read_source)
    paths = {docker_path, *map(Path, inputs)}
    files = {
        path.as_posix(): hashlib.sha256(read_source(root / path)).hexdigest()
        for path in paths
        if not path.name.endswith(".dockerignore")
    }
    reviewed = json.dumps([name, build, defaults, files], sort_keys=True)
    return hashlib.sha256(reviewed.encode()).hexdigest()


def recipe_variables(root, document, names):
    """Supply the recipe labels referenced by the selected Bake targets."""
    labels = {
        name: recipe_identity(root, document, name)
        for name in names
        if RECIPE_LABEL in document["target"].get(name, {}).get("labels", {})
    }
    return {RECIPE_VARIABLE: json.dumps(labels)}


def main():
    """Print the approved builder coordinates for a named image."""
    if sys.argv[1:] == ["k3s-identities"]:
        document = json.loads(BAKE.read_bytes())
        names = document["group"]["k3s"]["targets"]
        variables = recipe_variables(Path.cwd(), document, names)
        print(variables[RECIPE_VARIABLE])
        return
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
