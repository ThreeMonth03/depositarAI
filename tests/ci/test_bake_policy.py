"""Exercise Bake parity without packages, Helm or a Docker daemon."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.ci import bake_policy, ci_image
from search.operations import image_recipes

pytestmark = pytest.mark.integration


class BakePolicyTest(unittest.TestCase):
    def setUp(self):
        self.document = bake_policy.load(bake_policy.ROOT)

    def test_checkout_matches_all_recipes(self):
        self.assertEqual(bake_policy.validate(self.document), 17)

    def test_recipe_identity_tracks_bake_arguments_and_defaults(self):
        root = bake_policy.ROOT
        before = image_recipes.recipe_identity(root, self.document, "web")
        self.document["variable"]["SOURCE_REVISION"]["default"] = "different"
        self.assertNotEqual(
            before, image_recipes.recipe_identity(root, self.document, "web")
        )
        self.document["variable"]["SOURCE_REVISION"]["default"] = "development"
        self.document["target"]["web"]["args"]["SOURCE_REVISION"] = "literal"
        self.assertNotEqual(
            before, image_recipes.recipe_identity(root, self.document, "web")
        )

    def test_recipe_identity_tracks_shipped_file_and_base_pin(self):
        root = bake_policy.ROOT
        before = image_recipes.recipe_identity(root, self.document, "web")
        read_bytes = Path.read_bytes
        for relative, change in (
            ("search/web/app.py", lambda raw: raw + b"\n# shipped source\n"),
            (
                "deploy/docker/web/Dockerfile",
                lambda raw: raw.replace(b"@sha256:f0fa", b"@sha256:a0fa", 1),
            ),
        ):
            with (
                self.subTest(path=relative),
                patch.object(Path, "read_bytes", autospec=True) as read,
            ):
                read.side_effect = (
                    lambda path, change=change, relative=relative: (
                        change(read_bytes(path))
                        if path == root / relative
                        else read_bytes(path)
                    )
                )
                self.assertNotEqual(
                    before,
                    image_recipes.recipe_identity(root, self.document, "web"),
                )

    def test_ignore_comment_keeps_public_edge_and_web_identity(self):
        names = ["public-edge", "web-nginx", "conversation-api"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--shared",
                    "-q",
                    str(bake_policy.ROOT),
                    temporary,
                ],
                check=True,
            )
            before = image_recipes.recipe_variables(root, self.document, names)
            for name in {"web-nginx", "conversation-api"}:
                recipe = image_recipes.BUILD_RECIPES[name]
                with (root / (recipe.dockerfile + ".dockerignore")).open(
                    "ab"
                ) as stream:
                    stream.write(b"\n# harmless context comment\n")
            self.assertEqual(
                before,
                image_recipes.recipe_variables(root, self.document, names),
            )
        labels = json.loads(before[image_recipes.RECIPE_VARIABLE])
        self.assertEqual(set(names), labels.keys())

    def test_duplicate_target_key_fails_on_load(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / bake_policy.BAKE
            path.parent.mkdir(parents=True)
            path.write_text(
                '{"target":{"api-tests":{},"api-tests":{}}}', encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "duplicate key"):
                bake_policy.load(root)

    def test_missing_image_or_ci_context_target_fails(self):
        for name in ("filtered-embedding", "api-tests", "web-context", "ci"):
            with self.subTest(name=name):
                del self.document["target"][name]
                with self.assertRaisesRegex(ValueError, "target IDs"):
                    bake_policy.validate(self.document)
                self.document = bake_policy.load(bake_policy.ROOT)

    def test_extra_lane_with_duplicate_recipe_fails(self):
        targets = self.document["target"]
        targets["scan-duplicate"] = targets["session-redis"].copy()
        with self.assertRaisesRegex(ValueError, "target IDs"):
            bake_policy.validate(self.document)

    def test_changed_build_coordinates_and_tag_fail(self):
        for field, value in {
            "context": "deploy/docker/ollama",
            "dockerfile": "../redis/Dockerfile",
            "target": "scope-model",
            "platforms": ["linux/arm64"],
            "tags": ["fixture.test/changed:ci"],
        }.items():
            with self.subTest(field=field):
                target = self.document["target"]["filtered-embedding"]
                target[field] = value
                with self.assertRaisesRegex(ValueError, f"Bake {field}"):
                    bake_policy.validate(self.document)
                self.document = bake_policy.load(bake_policy.ROOT)

    def test_group_roles_and_duplicate_members_fail(self):
        for name, target in (
            ("release", "api-tests"),
            ("k3s", "web"),
            ("scan", "api-tests"),
            ("check", "web-context"),
        ):
            with self.subTest(group=name):
                members = self.document["group"][name]["targets"]
                members.append(target)
                with self.assertRaisesRegex(ValueError, f"{name}: Bake group"):
                    bake_policy.validate(self.document)
                members.pop()

    def test_override_opensearch_arg_fails(self):
        target = self.document["target"]["opensearch-search"]
        target["args"] = {"OPENSEARCH_BASE_IMAGE": "${OPENSEARCH_BASE_IMAGE}"}
        with self.assertRaisesRegex(ValueError, "unexpected .* target fields"):
            bake_policy.validate(self.document)

    def test_named_context_and_base_literal_fail(self):
        web = self.document["target"]["web"]
        base = "example.test/base:fixture@sha256:" + "a" * 64
        args = web["args"]
        web["contexts"] = {"python-base": "docker-image://" + base}
        with self.assertRaisesRegex(ValueError, "unexpected .* target fields"):
            bake_policy.validate(self.document)
        del web["contexts"]
        web["args"] = {**args, "PYTHON_BASE_IMAGE": base}
        with self.assertRaisesRegex(ValueError, "Bake args"):
            bake_policy.validate(self.document)

    def test_chart_resolves_workload_aliases_and_excludes_pinned_pulls(self):
        source = (
            "web: &application\n"
            "  env:\n"
            "    imageKey: ignored\n"
            "alias:\n"
            "  <<: *application\n"
            "  imageKey: web\n"
            "published:\n"
            f"  image: example.test/fixture@sha256:{'a' * 64}\n"
        )
        self.assertEqual(bake_policy.chart_images(source), {"web"})

    def test_chart_alias_to_unknown_image_fails(self):
        source = (bake_policy.ROOT / bake_policy.CHART).read_text()
        modified = source.replace("imageKey: scope-model", "imageKey: unknown")
        original = Path.read_text
        with patch.object(Path, "read_text", autospec=True) as read:
            read.side_effect = lambda path, **kw: (
                modified
                if path == bake_policy.ROOT / bake_policy.CHART
                else original(path, **kw)
            )
            with self.assertRaisesRegex(ValueError, "chart image keys differ"):
                bake_policy.validate(self.document)

    def test_effective_ignore_matches_each_context_rule(self):
        opensearch = self.document["target"]["opensearch-search"]
        recipe = image_recipes.BUILD_RECIPES["opensearch-search"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / recipe.context
            directory.mkdir(parents=True)
            (directory / ".dockerignore").touch()
            (directory / "Dockerfile.dockerignore").touch()
            with self.assertRaisesRegex(ValueError, "effective Docker ignore"):
                bake_policy.check_target(
                    root,
                    "opensearch-search",
                    opensearch,
                    bake_policy.Target(recipe),
                )

    def test_ci_bootstrap_build_platform_and_path(self):
        target = self.document["target"]["ci"]
        with (
            patch.object(ci_image, "image_id", return_value=None),
            patch.object(ci_image, "require_image"),
            patch.object(ci_image.subprocess, "run") as run,
        ):
            ci_image.build("depositarai-ci:fixture")
        argv = run.call_args.args[0]
        self.assertEqual(ci_image.ROOT / target["context"], Path(argv[-1]))
        self.assertEqual(
            ci_image.ROOT / target["context"] / target["dockerfile"],
            Path(argv[argv.index("--file") + 1]),
        )
        self.assertEqual(
            target["platforms"], [argv[argv.index("--platform") + 1]]
        )
