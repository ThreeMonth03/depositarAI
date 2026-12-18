"""Approved image build coordinates and inputs shared by CI and releases."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

PLATFORM = "linux/amd64"
RECIPE_PATH = "search/operations/image_recipes.py"
OLLAMA_IMAGE = (
    "ollama/ollama:0.40.22@sha256:"
    "d7edb5650ebf7affccf385e66c64dd65c73bb4d49b8d56f9d1250f5873ffcc06"
)
APISIX_IMAGE = (
    "apache/apisix:3.21.0-debian@sha256:"
    "1741a8e1186e5c39ea10e6b4fb3e682534d1705efb8328195de5b41ad0657380"
)
ANUBIS_IMAGE = (
    "ghcr.io/techarohq/anubis:v1.29.0@sha256:"
    "cb7de96564da9b3f9de363af9f931ac7cb4cbc02243befc58387e31745b96e27"
)
ROLLBACK_REDIS_IMAGE = (
    "redis:8.4.2-alpine@sha256:"
    "e1b6db24cb4fdd89f4bc9be09f671ea3bec92fbd7042554f76c34aa2be9b59ad"
)

# These pins also appear in the byte-pinned catalog recipe. Tests check both.
APPROVED_OPENSEARCH_BASE = (
    "ghcr.io/codelibs/fess-opensearch:3.10.1@sha256:"
    "d8475fc8e0169c7a266ecd2c8602cee853d44d4f0576a310ae57bd0c453e8a6f"
)
FILTERED_EMBEDDING_BASE = (
    "ollama/ollama:0.40.21@sha256:"
    "8079c3b9ed3c128e1eb2f5f59157f5ad895b7050eb8a9fcd4c06f496b282c3fd"
)
UV_BASE = (
    "ghcr.io/astral-sh/uv:0.11.33@sha256:"
    "77280f2f771df71f90786c314fe1bbc1e023feac652969bbf139c280babf2eb7"
)
PYTHON_BASE = (
    "python:3.13.18-slim-bookworm@sha256:"
    "f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3"
)
NODE_BASE = (
    "node:24.24.0-bookworm-slim@sha256:"
    "115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8"
)
RERANKER_BASE = (
    "pytorch/pytorch:2.14.1-cuda12.6-cudnn9-runtime@sha256:"
    "1262abc856a428933c0477b4be87079173a0b087b7691c47fcb396b7b5775c56"
)
NGINX_BASE = (
    "nginx:1.30.9-alpine@sha256:"
    "f4d899d80aace5e118306956588eb256be0a1bcac97058d98e4788cd1c9082d5"
)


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
    "bundle.py codec.py embedding.py index_name.py metadata.py regions.py "
    "spatial.py",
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
        "condition_edits.py cues.py decisions.py engine.py extract.py "
        "file_edits.py file_grounding.py notice_codes.py notices.py "
        "periods.py places.py planner_models.py planner_schema.py propose.py "
        "public_replies.py rules.py time.py translation.py turn_replies.py "
        "wire_types.py worker.py",
    )
    | _paths(
        "search/api/conversation/check/",
        "__init__.py action.py evidence.py files.py language.py "
        "language_cues.py place.py time.py",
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
        "results.py schemas.py worker.py",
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

# The reviewed closure includes the COPY inputs and pinned bases.
RECIPES = {
    "conversation-api": {
        "dockerfile": "deploy/docker/api/Dockerfile",
        "dockerfile_sha256": "059b3f3776b2f657d3aca5c24a287512"
        "5ca8af3e3ac0eacf9252b0d13e5ae65d",
        "dockerignore_sha256": "f6533e0379c97168eb54af1f5"
        "fe4ec889133e517791373de82aa2e29c716bf51",
        "bases": (UV_BASE, PYTHON_BASE),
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
            "search/operations/__init__.py",
            "search/operations/shared/__init__.py",
            "search/operations/shared/runtime_probe.py",
            "search/request_policy.py",
        },
        "patterns": API_PATTERNS,
    },
    "web": {
        "dockerfile": "deploy/docker/web/Dockerfile",
        "dockerfile_sha256": "f15615d885109aec557cb918a3a23a9a"
        "c7d0648e1bae07f224beb74162780377",
        "bases": (UV_BASE, PYTHON_BASE),
    },
    "reranker": {
        "dockerfile": "deploy/docker/reranker/Dockerfile",
        "dockerfile_sha256": "44019111c7ddb088aa28695601d91c54"
        "9d6d589dde510f59a5908f029d28e6fa",
        "bases": (UV_BASE, RERANKER_BASE),
    },
    "web-nginx": {
        "dockerfile": "deploy/docker/web-nginx/Dockerfile",
        "dockerfile_sha256": "0c3d2b1f26fa6aa2f270d24376ca3341"
        "03b95e275336a71066a5ab1338d19f99",
        "bases": (NODE_BASE, NGINX_BASE),
    },
}


class BuildRecipe(NamedTuple):
    dockerfile: str
    context: str = "."
    target: str = ""
    base: str | None = None
    inputs: tuple[str, ...] = ()


BUILD_RECIPES = {
    name: BuildRecipe(
        recipe["dockerfile"],
        target="production" if name == "conversation-api" else "",
        base=recipe["bases"][-1],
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
            "deploy/docker/ollama",
            "filtered-embedding",
            FILTERED_EMBEDDING_BASE,
        ),
        "scope-model": BuildRecipe(
            "deploy/docker/ollama/Dockerfile",
            "deploy/docker/ollama",
            "scope-model",
            OLLAMA_IMAGE,
        ),
        "session-redis": BuildRecipe(
            "deploy/docker/redis/Dockerfile",
            "deploy/docker/redis",
            "session-redis",
        ),
        "public-edge": BuildRecipe(
            RECIPES["web-nginx"]["dockerfile"],
            target="runtime-base",
            base=NGINX_BASE,
        ),
        "resource-extractor": BuildRecipe(
            "deploy/docker/extractor/Dockerfile",
            inputs=(
                "deploy/docker/extractor/Main.java",
                "deploy/docker/extractor/log4j2.xml",
            ),
        ),
        "reranker-base": BuildRecipe(
            RECIPES["reranker"]["dockerfile"],
            target="runtime-base",
            base=RERANKER_BASE,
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


def reviewed_recipes(recipes=None, *, read_ignore=None):
    """Resolve exact inventories for the reviewed build recipes."""
    if recipes is None:
        recipes = RECIPES
    root = Path(__file__).resolve().parents[2]
    resolved = {}
    for name, recipe in recipes.items():
        if "inputs" not in recipe:
            path = recipe["dockerfile"] + ".dockerignore"
            raw = (
                (root / path).read_bytes()
                if read_ignore is None
                else read_ignore(path)
            )
            recipe = {
                **recipe,
                "inputs": inventory_paths(raw),
                "patterns": (),
                "dockerignore_sha256": hashlib.sha256(raw).hexdigest(),
            }
        resolved[name] = recipe
    return resolved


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
