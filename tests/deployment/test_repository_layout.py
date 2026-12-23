"""Guard the current product layout and sealed operator build context."""

from __future__ import annotations

import json
import re
import shlex
import unittest
from pathlib import Path

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
PRODUCTION_DOCKERFILES = (
    "api/Dockerfile",
    "extractor/Dockerfile",
    "opensearch/Dockerfile",
    "reranker/Dockerfile",
    "web/Dockerfile",
    "web-nginx/Dockerfile",
)
RETIRED_NAMESPACES = (
    "src/depositarai/api/native_search.py",
    "src/depositarai/api/native_pipeline.py",
    "src/depositarai/api/retrieval/fess.py",
    "src/depositarai/api/provision.py",
    "src/depositarai/catalog/client.py",
    "docs/openapi.json",
    "src/depositarai/catalog_bundle.py",
    "src/depositarai/relevance_gate.py",
    "src/depositarai/tests/test_relevance_gate.py",
    "src/depositarai/examples/relevance-heldout.example.jsonl",
    "src/depositarai/evaluation",
    "research/docker",
    "research/deployment",
    "src/depositarai/api/planned",
    "deploy/docker/api-nginx",
)


def copy_sources(source: str) -> list[str]:
    """Read local COPY inputs; build-stage --from inputs are not host paths."""
    sources = []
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
            else shlex.split(arguments, comments=True)
        )
        if len(words) < 2 or any(word.startswith("--") for word in words):
            raise ValueError(f"unsupported COPY instruction: {line}")
        sources.extend(words[:-1])
    return sources


class RepositoryLayoutTests(unittest.TestCase):
    def test_assets_match_the_current_product_layout(self) -> None:
        new_paths = [
            f"deploy/docker/{name}" for name in PRODUCTION_DOCKERFILES
        ]
        new_paths += [
            "deploy/config/web-nginx/nginx.conf",
            "deploy/config/opensearch/opensearch.yml",
            "deploy/config/opensearch/internal_users.yml.in",
            "deploy/config/opensearch/roles.yml",
            "deploy/config/opensearch/roles_mapping.yml",
            "deploy/docker/opensearch/opensearch_healthcheck.py",
        ]
        for relative in new_paths:
            with self.subTest(new=relative):
                self.assertTrue((ROOT / relative).is_file(), relative)
        for relative in RETIRED_NAMESPACES:
            with self.subTest(old=relative):
                path = ROOT / relative
                self.assertFalse(path.exists() or path.is_symlink(), relative)

    def test_local_copy_sources_exist_in_each_actual_build_context(
        self,
    ) -> None:
        dockerfiles = [
            ROOT / "deploy/docker" / name for name in PRODUCTION_DOCKERFILES
        ]
        for dockerfile in dockerfiles:
            with self.subTest(dockerfile=str(dockerfile.relative_to(ROOT))):
                sources = copy_sources(dockerfile.read_text())
                self.assertTrue(sources)
                context = ROOT
                if dockerfile.parent.name == "opensearch":
                    context = dockerfile.parent
                for source in sources:
                    self.assertFalse(Path(source).is_absolute(), source)
                    self.assertNotIn("..", Path(source).parts, source)
                    if source == ".":
                        self.assertTrue(context.is_dir(), source)
                        continue
                    matches = list(context.glob(source))
                    self.assertTrue(
                        matches, f"missing COPY {source} in {context}"
                    )
                    self.assertTrue(
                        all(path.exists() for path in matches), source
                    )

    def test_every_docker_context_has_an_explicit_deny_all_allowlist(
        self,
    ) -> None:
        dockerfiles = [
            ROOT / "deploy/docker" / name for name in PRODUCTION_DOCKERFILES
        ]
        for dockerfile in dockerfiles:
            with self.subTest(dockerfile=str(dockerfile.relative_to(ROOT))):
                ignore = dockerfile.with_name(
                    dockerfile.name + ".dockerignore"
                )
                if dockerfile.parent.name == "opensearch":
                    ignore = dockerfile.parent / ".dockerignore"
                self.assertTrue(ignore.is_file(), str(ignore))
                patterns = [
                    line.strip()
                    for line in ignore.read_text().splitlines()
                    if line.strip() and not line.lstrip().startswith("#")
                ]
                self.assertEqual("**", patterns[0])
                for index, pattern in enumerate(patterns[1:], start=1):
                    if not pattern.startswith("!"):
                        # Exclusions narrow directory exceptions before files
                        # reopen.
                        continue
                    self.assertNotIn(
                        pattern, {"!**", "!**/", "!*", "!*/", "!./"}
                    )
                    self.assertNotIn(".env", pattern)
                    self.assertNotIn(
                        "models", Path(pattern.removeprefix("!")).parts
                    )
                    if pattern.endswith("/"):
                        self.assertLess(index + 1, len(patterns), pattern)
                        self.assertEqual(
                            pattern[1:] + "**", patterns[index + 1]
                        )

    def test_copy_parser_skips_build_stages_and_retains_local_sources(
        self,
    ) -> None:
        self.assertEqual(
            ["first.lock", "second.lock", "other.lock"],
            copy_sources(
                "COPY --chown=root:root first.lock "
                + "\\"
                + "\n second.lock /tmp/\n"
                "COPY --from=assets /web/dist /app/web-dist\n"
                'COPY ["other.lock", "/tmp/other.lock"]\n'
            ),
        )


if __name__ == "__main__":
    unittest.main()
