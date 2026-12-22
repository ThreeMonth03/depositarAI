"""Exercise Bake parity without packages, Helm or a Docker daemon."""

import json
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

    def test_ci_image_build_follows_its_bake_target_in_the_ci_slice(self):
        target = {
            "context": "fixture",
            "dockerfile": "ci/Dockerfile",
            "platforms": ["linux/fixture"],
        }
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(ci_image, "ROOT", Path(temporary)),
            patch.object(ci_image, "image_id", return_value=None),
            patch.object(ci_image, "require_image"),
            patch.object(ci_image.subprocess, "run") as run,
        ):
            bake = Path(temporary) / bake_policy.BAKE
            bake.parent.mkdir(parents=True)
            bake.write_text(json.dumps({"target": {"ci": target}}))
            ci_image.build("depositarai-ci:fixture")
        context = f"{temporary}/fixture"
        self.assertEqual(
            run.call_args.args[0],
            [
                "docker",
                "build",
                f"--cgroup-parent={ci_image.CI_SLICE}",
                "--platform",
                "linux/fixture",
                "--file",
                f"{context}/ci/Dockerfile",
                "--tag",
                "depositarai-ci:fixture",
                context,
            ],
        )
