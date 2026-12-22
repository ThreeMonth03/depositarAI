"""Check that both passes of the YAML gate reject bad values."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from shutil import which

from search.operations.shared.paths import repository_root

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.integration

ROOT = repository_root()


@unittest.skipUnless(which("yamllint"), "requires the locked lint tools")
class YamlLintTests(unittest.TestCase):
    def test_workflow_yaml_fails_the_shared_check(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / ".github").mkdir()
            (repo / ".github" / "fixture.yml").write_text(
                "on: 1\non: 2\nmode: 0644\nother: 0o644\n"
            )
            (repo / ".yamllint.yml").write_bytes(
                (ROOT / ".yamllint.yml").read_bytes()
            )
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "add", ".github"], cwd=repo, check=True)
            result = subprocess.run(
                ["bash", ROOT / "scripts/ci/static-check.sh", "yaml"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(".github/fixture.yml", result.stdout)
        self.assertIn("key-duplicates", result.stdout)
        self.assertIn('implicit octal value "0644"', result.stdout)
        self.assertIn('explicit octal value "0o644"', result.stdout)

    @unittest.skipUnless(which("helm"), "requires the pinned Helm tool")
    def test_each_helm_yaml_template_has_a_rendered_fixture(self):
        charts = {
            "deploy/charts/observability": "observability",
            "deploy/k3s/chart": "depositarai-shadow",
        }
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(
                [
                    "bash",
                    "scripts/ci/render-chart-fixtures.sh",
                    "helm",
                    directory,
                    "--yaml",
                ],
                cwd=ROOT,
                check=True,
            )
            sources = {
                line
                for manifest in Path(directory).glob("*.yaml")
                for line in manifest.read_text().splitlines()
                if line.startswith("# Source: ")
            }
        for path, name in charts.items():
            chart = ROOT / path
            for template in (chart / "templates").rglob("*"):
                if template.suffix in {".yaml", ".yml"}:
                    relative = template.relative_to(chart)
                    self.assertIn(f"# Source: {name}/{relative}", sources)

    def test_embedded_yaml_names_the_configmap_and_key(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "rendered.yaml").write_text(
                "kind: ConfigMap\nmetadata: {name: example}\ndata:\n"
                "  settings.yaml: |\n    port: 10\n    port: 20\n"
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "scripts.ci.lint_chart_config_yaml",
                    directory,
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("rendered.yaml:example:settings.yaml:2:1", result.stdout)
        self.assertIn("key-duplicates", result.stdout)
