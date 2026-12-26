"""Keep product image inputs explicit, hash-locked and independent of tests."""

from __future__ import annotations

import json
import re
import shlex
import unittest

import tomllib

from depositarai.operations import dockerfile as dockerfile_parser
from depositarai.operations import image_recipes
from depositarai.operations.shared.paths import repository_root
from scripts.ci.images.image_context import API_PROGRAM
from scripts.ci.images.source_imports import imported_files

ROOT = repository_root()
API_DOCKERFILE = "deploy/docker/api/Dockerfile"
RERANKER_DOCKERFILE = "deploy/docker/reranker/Dockerfile"
PROFILE_INSTALLER = "scripts/ci/install/install_python_profile.py"
LOCK_INPUTS = {"dependencies/pyproject.toml", "dependencies/uv.lock"}
RUNTIME_DOCKERFILES = (
    API_DOCKERFILE,
    RERANKER_DOCKERFILE,
    "deploy/docker/web/Dockerfile",
)


def copy_sources(source: str) -> list[str]:
    """Extract the simple local COPY forms used by the product images."""
    inputs = []
    for line in re.sub(r"\\\s*\n", " ", source).splitlines():
        instruction, _, arguments = line.strip().partition(" ")
        if instruction.upper() != "COPY":
            continue
        if re.search(r"(?:^|\s)--from(?:=|\s)", arguments):
            continue
        arguments = re.sub(r"^(?:--[\w-]+=\S+\s+)+", "", arguments)
        words = (
            json.loads(arguments)
            if arguments.startswith("[")
            else shlex.split(arguments)
        )
        inputs.extend(words[:-1])
    return inputs


class RuntimeDependencyTests(unittest.TestCase):
    def test_runtime_dependencies_pin_versions_and_wheel_sha256(self) -> None:
        lock = tomllib.loads((ROOT / "dependencies/uv.lock").read_text())
        packages = [
            package
            for package in lock["package"]
            if "registry" in package["source"]
        ]
        self.assertTrue(packages)
        for package in packages:
            with self.subTest(package=package["name"]):
                self.assertTrue(package["version"])
                artifacts = package.get("wheels", []) + (
                    [package["sdist"]] if "sdist" in package else []
                )
                self.assertTrue(artifacts)
                for artifact in artifacts:
                    self.assertRegex(
                        artifact["hash"], r"^sha256:[a-f0-9]{64}$"
                    )

    def test_product_dockerfiles_do_not_copy_research_paths(self) -> None:
        for dockerfile in sorted(
            (ROOT / "deploy/docker").rglob("*Dockerfile")
        ):
            with self.subTest(
                dockerfile=dockerfile.relative_to(ROOT).as_posix()
            ):
                for source in copy_sources(
                    dockerfile.read_text(encoding="utf-8")
                ):
                    self.assertFalse(
                        source.startswith("src/depositarai/evaluation/")
                    )
                    self.assertFalse(source.startswith("research/"))

    def test_product_images_copy_the_formal_lock_and_include_it_in_context(
        self,
    ) -> None:
        recipes = {
            recipe["dockerfile"]: recipe["inputs"]
            for name, recipe in image_recipes.reviewed_recipes().items()
            if name not in image_recipes.NAMED_INPUTS
        }
        for image in RUNTIME_DOCKERFILES:
            with self.subTest(image=image):
                dockerfile = ROOT / image
                source = dockerfile.read_text(encoding="utf-8")
                self.assertTrue(
                    all((ROOT / lock).is_file() for lock in LOCK_INPUTS)
                )
                self.assertLessEqual(LOCK_INPUTS, recipes[image])
                self.assertIn("source=/ctx/dependencies,target=/deps", source)
                self.assertIn(
                    dockerfile_parser.base(str(dockerfile), "uv-base"), source
                )
                self.assertIn(PROFILE_INSTALLER, recipes[image])
                self.assertIn(
                    f"source=/ctx/{PROFILE_INSTALLER},"
                    f"target=/build/{PROFILE_INSTALLER}",
                    source,
                )
                self.assertIn("--install-export /tmp/", source)

    def test_conversation_image_has_the_product_entrypoint_and_limits(
        self,
    ) -> None:
        dockerfile = ROOT / "deploy/docker/api/Dockerfile"
        source = dockerfile.read_text(encoding="utf-8")
        commands = re.findall(r"(?m)^CMD (.+)$", source)
        self.assertEqual(len(commands), 1)
        command = json.loads(commands[0])
        self.assertEqual(
            command[:4],
            [
                "python",
                "-m",
                "uvicorn",
                "depositarai.api.conversation.app:create_app",
            ],
        )
        self.assertIn("--factory", command)
        self.assertEqual(command[command.index("--workers") + 1], "1")
        self.assertEqual(
            command[command.index("--limit-concurrency") + 1], "16"
        )
        self.assertIn("--no-access-log", command)
        self.assertIn("--no-proxy-headers", command)
        self.assertIn("WORKDIR /app", source.splitlines())
        self.assertNotRegex(source, r"(?m)^ENTRYPOINT ")
        self.assertNotIn("depositarai.api.planned.app", source)
        self.assertIn("USER 1000:1000", source)
        self.assertIn(
            "org.opencontainers.image.revision=$SOURCE_REVISION", source
        )

    def test_runtime_recipe_contains_current_retrieval_and_shared_contract(
        self,
    ):
        recipe = image_recipes.reviewed_recipes()["conversation-api"]
        self.assertEqual(set(), imported_files(API_PROGRAM) - recipe["inputs"])
        for source in (
            "src/depositarai/api/retrieval/__init__.py",
            "src/depositarai/api/retrieval/engine.py",
            "src/depositarai/api/retrieval/schemas.py",
            "src/depositarai/api/retrieval/retrieval_backend.py",
            "src/depositarai/api/shared/schemas.py",
        ):
            with self.subTest(source=source):
                self.assertIn(source, recipe["inputs"])
        for source in recipe["inputs"]:
            with self.subTest(source=source):
                self.assertFalse(
                    source.startswith("src/depositarai/api/planned/")
                )
                self.assertNotIn(
                    source,
                    {
                        "src/depositarai/api/app.py",
                        "src/depositarai/api/engine.py",
                        "src/depositarai/api/schemas.py",
                        "src/depositarai/api/selector.py",
                    },
                )

    def test_web_contract_shares_metadata_without_retrieval_implementation(
        self,
    ):
        metadata = "src/depositarai/api/retrieval/metadata.py"
        results = "src/depositarai/api/retrieval/results.py"
        recipes = image_recipes.reviewed_recipes()
        for service in ("conversation-api", "web"):
            with self.subTest(service=service):
                for shared in (
                    metadata,
                    "src/depositarai/api/conversation/wire/types.py",
                    "src/depositarai/api/shared/catalog_limits.py",
                    "src/depositarai/api/shared/dates.py",
                ):
                    self.assertIn(shared, recipes[service]["inputs"])
        self.assertIn(results, recipes["conversation-api"]["inputs"])
        self.assertNotIn(results, recipes["web"]["inputs"])

    def test_api_test_target_cannot_supply_test_files_to_production(
        self,
    ) -> None:
        source = (ROOT / API_DOCKERFILE).read_text()
        before, source = source.split("FROM python-base AS runtime\n")
        _, sources = before.split("FROM python-base AS sources\n")
        runtime, test_stage = source.split("FROM runtime AS tests\n")
        test_stage, production = test_stage.split(
            "FROM runtime AS production\n"
        )
        self.assertIn("--only-group api-test --only-group lint", test_stage)
        self.assertIn("source=/ctx/dependencies,target=/deps", test_stage)
        self.assertIn("rm /tmp/test.lock", test_stage)
        self.assertIn("--install-export /tmp/test.lock", test_stage)
        self.assertEqual([], copy_sources(test_stage))
        self.assertEqual([], copy_sources(production))
        self.assertNotIn("--mount", production)
        self.assertNotIn("--only-group api-test", runtime + production)
        self.assertIn("python -m pip uninstall -y pip", production)
        # Only the package and the analyzer's stop words enter the API.
        stopwords = "deploy/config/opensearch/dictionary/en/stopwords.txt"
        self.assertEqual(
            ["src/depositarai/", stopwords], copy_sources(sources)
        )
        self.assertIn(
            f"COPY {stopwords} /app/depositarai/words/en/\n", sources
        )
        self.assertEqual([], copy_sources(runtime))
        copies = re.findall(r"^COPY .*", runtime + production, re.M)
        self.assertEqual(
            ["COPY --from=sources /app/depositarai/ /app/depositarai/"], copies
        )
        recipe = image_recipes.reviewed_recipes()["conversation-api"]
        self.assertIn(stopwords, recipe["inputs"])
        self.assertFalse(
            any(path.startswith("tests/") for path in recipe["inputs"])
        )


if __name__ == "__main__":
    unittest.main()
