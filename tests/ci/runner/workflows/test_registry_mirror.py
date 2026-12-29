"""Check mirror addresses and image pins for builds and probes."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts.ci.images import registry

from .fixtures import ROOT, setup_commands, workflow_job_steps


class RegistryMirrorWorkflowTests(unittest.TestCase):
    @staticmethod
    def official_pins(dockerfile):
        source = dockerfile.read_text()
        return set(
            re.findall(
                r"(?<![\w./-])((?:docker\.io/library/)?([\w-]+)"
                r"(?::[\w.-]+)?@(sha256:[a-f0-9]{64}))\b",
                source,
            )
        )

    def test_builds_use_each_official_base_from_the_mirror_at_its_pin(self):
        names = set()
        recipes = json.loads((ROOT / registry.BAKE).read_text())["target"]
        for target in recipes:
            recipe = recipes[target]
            dockerfile = ROOT / recipe["context"] / recipe["dockerfile"]
            with (
                self.subTest(target=target),
                patch.object(registry, "_docker", return_value=(0, "")) as run,
            ):
                pins = self.official_pins(dockerfile)
                names.update(name for _, name, _ in pins)
                self.assertEqual(0, registry.bake_target(target, []))
                command = run.call_args.args[0]
                self.assertEqual(["docker", "buildx", "bake"], command[:3])
                self.assertEqual(
                    {
                        (
                            f"{target}.contexts.{original}=docker-image://"
                            f"mirror.gcr.io/library/{name}@{digest}"
                        )
                        for original, name, digest in pins
                    },
                    {
                        command[index + 1]
                        for index, arg in enumerate(command)
                        if arg == "--set"
                    },
                )
        self.assertTrue(
            {"eclipse-temurin", "nginx", "node", "python"} <= names
        )

    def test_node_and_python_probe_pulls_use_the_same_pins_as_builds(self):
        web = (ROOT / "scripts/ci/web/web-build.sh").read_text()
        node = next(
            original
            for original, name, _ in self.official_pins(
                ROOT / "deploy/docker/web-nginx/Dockerfile"
            )
            if name == "node"
        )
        owner = "deploy/docker/web-nginx/Dockerfile"
        lookup = [
            "-B",
            "-m",
            "depositarai.operations.dockerfile",
            owner,
            "node-base",
        ]
        command = f"$(python3 {' '.join(lookup)})"
        self.assertIn(f'node_image="mirror.gcr.io/library/{command}"', web)
        resolved = subprocess.check_output(
            [sys.executable, *lookup], cwd=ROOT, text=True, timeout=10
        )
        self.assertEqual(resolved.strip(), node)
        self.assertIn('scripts/ci/images/registry.py pull "$node_image"', web)

        from tests.support.public_entry_images import PROBE_IMAGE

        ((_, _, digest),) = self.official_pins(
            ROOT / "deploy/docker/api/Dockerfile"
        )
        self.assertEqual(f"mirror.gcr.io/library/python@{digest}", PROBE_IMAGE)

    def test_fixture_runners_configure_the_pull_mirror_before_the_gates(self):
        ci = workflow_job_steps("ci")
        engine, mirror = (
            f'bash scripts/ci/install/{script}.sh "$RUNNER_TEMP"'
            for script in ("install-test-engine", "install-registry-mirror")
        )
        self.assertIn(mirror, setup_commands(ci["website-fixture"]))
        # The engine package replaces the mirror configuration.
        commands = setup_commands(ci["website-suites"])
        self.assertLess(commands.index(engine), commands.index(mirror))
        setup = (
            ROOT / "scripts/ci/install/install-registry-mirror.sh"
        ).read_text()
        self.assertIn("readonly mirror='https://mirror.gcr.io'", setup)
        self.assertIn('"registry-mirrors" = [$mirror]', setup)
