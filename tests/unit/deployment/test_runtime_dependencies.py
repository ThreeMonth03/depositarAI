"""Keep product image inputs explicit, hash-locked and independent of tests."""

from __future__ import annotations

from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
import shlex
import unittest

from search.operations.deployment import source_bundle
from tests.unit.deployment.test_product_module_boundaries import (
    module_context,
    source_dependencies,
)


ROOT = Path(__file__).resolve().parents[3]
API_DOCKERFILE = "deploy/docker/api/Dockerfile"
API_TEST_LOCK = "search/api/requirements-test.lock"
# The readiness probe and its docstring-only package initializers.
API_OPERATIONS = {
    "search/operations/__init__.py",
    "search/operations/shared/__init__.py",
    "search/operations/shared/runtime_probe.py",
}
RUNTIME_LOCKS = {
    API_DOCKERFILE: "search/api/requirements.lock",
    "deploy/docker/reranker/Dockerfile": "search/reranker/requirements.lock",
    "deploy/docker/web/Dockerfile": "search/web/requirements.lock",
}


def pinned_lines(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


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


def allowed_inputs(path: Path) -> list[str]:
    """Read leaf exceptions; directory resets are checked by layout policy.

    This helper checks declared COPY inputs, not full Dockerignore semantics.
    """
    lines = pinned_lines(path)
    if not lines or lines[0] != "**":
        raise ValueError("dependency contexts must start with deny-all")
    return [
        line[1:]
        for line in lines[1:]
        if line.startswith("!") and not line.endswith("/")
    ]


def matches_input(filename: str, pattern: str) -> bool:
    """Docker's * matches one path component, unlike fnmatch's full strings."""
    parts, patterns = filename.split("/"), pattern.split("/")
    return len(parts) == len(patterns) and all(
        fnmatchcase(part, item) for part, item in zip(parts, patterns)
    )


def api_import_files():
    """Walk local imports and include the initializers of their packages."""
    modules = {
        module_context(path.relative_to(ROOT))[0]: path
        for path in (ROOT / "search").rglob("*.py")
    }
    pending = {"search.api.conversation.app"}
    reached = set()
    while pending:
        name = pending.pop()
        reached.add(name)
        imports = source_dependencies(modules[name]) | {
            name.rpartition(".")[0]
        }
        pending.update((imports & modules.keys()) - reached)
    return {modules[name].relative_to(ROOT).as_posix() for name in reached}


def check_api_context(root: Path) -> None:
    """Validate the local export of BuildKit's context-inventory stage."""
    files = {
        path.relative_to(root)
        for path in root.rglob("*")
        if path.is_symlink() or not path.is_dir()
    }
    forbidden_parts = (
        "deploy operations tests eval evaluation web quality __pycache__"
    ).split()
    forbidden = {
        path.as_posix()
        for path in files
        if not set(path.parts).isdisjoint(forbidden_parts)
        or path.name.startswith("test_")
    } - API_OPERATIONS
    if forbidden:
        raise SystemExit(f"excluded files in API context: {sorted(forbidden)}")
    context = {path.as_posix() for path in files}
    imports = api_import_files()
    if missing := imports - context:
        raise SystemExit(f"API context missing imports: {sorted(missing)}")
    expected = source_bundle.RECIPES["conversation-api"]["inputs"] | {
        API_TEST_LOCK
    }
    if context != expected:
        raise SystemExit(
            f"API context differs: missing={sorted(expected - context)}, "
            f"extra={sorted(context - expected)}"
        )
    print(
        f"API context inventory matched: {len(context)} files, "
        f"{len(imports)} runtime imports"
    )


def check_product_context(name: str, root: Path) -> None:
    """Compare a BuildKit context export with its committed inventory."""
    recipe = source_bundle.RECIPES[name]
    ignore = ROOT / (recipe["dockerfile"] + ".dockerignore")
    expected = source_bundle.inventory_paths(ignore.read_bytes())
    files = {
        path.relative_to(root).as_posix(): path
        for path in root.rglob("*")
        if path.is_symlink() or not path.is_dir()
    }
    if files.keys() != expected:
        missing = sorted(expected - files.keys())
        extra = sorted(files.keys() - expected)
        raise SystemExit(f"{name} context differs: {missing=}, {extra=}")
    for relative, path in files.items():
        if (
            path.is_symlink()
            or path.read_bytes() != (ROOT / relative).read_bytes()
        ):
            raise SystemExit(f"{name} context bytes differ: {relative}")
    print(f"{name} context inventory matched: {len(files)} files")


class RuntimeDependencyTests(unittest.TestCase):
    def test_runtime_dependencies_pin_versions_and_wheel_sha256(self) -> None:
        for relative in set(RUNTIME_LOCKS.values()):
            source = re.sub(r"\\\s*\n\s*", " ", (ROOT / relative).read_text())
            entries = [
                line
                for line in source.splitlines()
                if line.strip() and not line.startswith("#")
            ]
            self.assertTrue(entries, relative)
            for line in entries:
                with self.subTest(lock=relative, entry=line):
                    package, *hashes = line.split()
                    self.assertRegex(
                        package,
                        r"^[A-Za-z0-9_.-]+(?:\[[A-Za-z0-9_,.-]+\])?==[^\s]+$",
                    )
                    self.assertTrue(hashes)
                    for digest in hashes:
                        self.assertRegex(
                            digest, r"^--hash=sha256:[0-9a-f]{64}$"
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
                    self.assertFalse(source.startswith("search/evaluation/"))
                    self.assertFalse(source.startswith("research/"))

    def test_product_images_copy_the_formal_lock_and_include_it_in_context(
        self,
    ) -> None:
        for image, lock in RUNTIME_LOCKS.items():
            with self.subTest(image=image):
                dockerfile = ROOT / image
                source = dockerfile.read_text(encoding="utf-8")
                self.assertTrue((ROOT / lock).is_file())
                self.assertEqual(copy_sources(source).count(lock), 1)
                if image != API_DOCKERFILE:
                    exceptions = allowed_inputs(
                        Path(str(dockerfile) + ".dockerignore")
                    )
                    self.assertTrue(
                        any(matches_input(lock, item) for item in exceptions)
                    )
                self.assertIn("--require-hashes", source)

    def test_sealed_recipes_include_every_local_copy_input(self) -> None:
        for name, recipe in source_bundle.reviewed_recipes().items():
            if name == "conversation-api":
                # The BuildKit inventory checks the API context in CI.
                continue
            dockerfile = ROOT / recipe["dockerfile"]
            exceptions = allowed_inputs(
                Path(str(dockerfile) + ".dockerignore")
            )
            for source in copy_sources(dockerfile.read_text(encoding="utf-8")):
                with self.subTest(image=name, source=source):
                    copied = set()
                    if source == ".":
                        # The BuildKit export covers the whole-context COPY.
                        continue
                    for path in ROOT.glob(source):
                        candidates = (
                            path.rglob("*") if path.is_dir() else (path,)
                        )
                        for candidate in candidates:
                            relative = candidate.relative_to(ROOT).as_posix()
                            if candidate.is_file() and any(
                                matches_input(relative, item)
                                for item in exceptions
                            ):
                                copied.add(relative)
                    self.assertTrue(copied, "COPY source has no allowed files")
                    self.assertFalse(
                        copied - recipe["inputs"],
                        "sealed context omits Docker COPY inputs: "
                        + repr(sorted(copied - recipe["inputs"])),
                    )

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
                "search.api.conversation.app:create_app",
            ],
        )
        self.assertIn("--factory", command)
        self.assertEqual(command[command.index("--workers") + 1], "1")
        self.assertEqual(
            command[command.index("--limit-concurrency") + 1], "16"
        )
        self.assertNotIn("search.api.planned.app", source)
        self.assertIn("USER 1000:1000", source)
        self.assertIn(
            "org.opencontainers.image.revision=$SOURCE_REVISION", source
        )

    def test_runtime_recipe_contains_current_retrieval_and_shared_contract(
        self,
    ):
        recipe = source_bundle.RECIPES["conversation-api"]
        for source in (
            "search/api/retrieval/__init__.py",
            "search/api/retrieval/engine.py",
            "search/api/retrieval/schemas.py",
            "search/api/retrieval/worker.py",
            "search/api/shared/schemas.py",
        ):
            with self.subTest(source=source):
                self.assertIn(source, recipe["inputs"])
        for source in recipe["inputs"]:
            with self.subTest(source=source):
                self.assertFalse(source.startswith("search/api/planned/"))
                self.assertNotIn(
                    source,
                    {
                        "search/api/app.py",
                        "search/api/engine.py",
                        "search/api/schemas.py",
                        "search/api/selector.py",
                    },
                )

    def test_web_contract_shares_metadata_without_retrieval_implementation(
        self,
    ):
        metadata = "search/api/retrieval/metadata.py"
        results = "search/api/retrieval/results.py"
        recipes = source_bundle.reviewed_recipes()
        for service in ("conversation-api", "web"):
            with self.subTest(service=service):
                for shared in (
                    metadata,
                    "search/api/conversation/decisions.py",
                    "search/api/shared/catalog_limits.py",
                    "search/api/shared/dates.py",
                ):
                    self.assertIn(shared, recipes[service]["inputs"])
        self.assertIn(
            results, source_bundle.RECIPES["conversation-api"]["inputs"]
        )
        self.assertNotIn(results, recipes["web"]["inputs"])

    def test_api_test_target_cannot_supply_test_files_to_production(
        self,
    ) -> None:
        source = (ROOT / API_DOCKERFILE).read_text()
        _, source = source.split("FROM base AS runtime\n")
        runtime, test_stage = source.split("FROM runtime AS tests\n")
        test_stage, production = test_stage.split(
            "FROM runtime AS production\n"
        )
        lock = API_TEST_LOCK
        self.assertIn("--mount=type=bind,source=" + lock, test_stage)
        self.assertIn("target=/tmp/test.lock,readonly", test_stage)
        self.assertIn("--require-hashes", test_stage)
        self.assertEqual([], copy_sources(test_stage))
        self.assertEqual([], copy_sources(production))
        self.assertNotIn("--mount", production)
        self.assertNotIn(lock, production)
        self.assertIn("python -m pip uninstall -y pip", production)
        for path in copy_sources(runtime):
            with self.subTest(path=path):
                self.assertNotEqual("search/api", path.rstrip("/"))
                self.assertNotEqual(lock, path)
                self.assertFalse(path.startswith("search/tests"))
        recipe = source_bundle.RECIPES["conversation-api"]
        self.assertNotIn(lock, recipe["inputs"])
        self.assertFalse(
            any(path.startswith("search/tests/") for path in recipe["inputs"])
        )


if __name__ == "__main__":
    unittest.main()
