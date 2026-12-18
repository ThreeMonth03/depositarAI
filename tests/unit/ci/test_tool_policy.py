"""Fixtures for the single-source CI tool rules."""

import unittest
from collections import Counter
from pathlib import Path

from scripts.ci import install_policy, tool_policy


class ToolPolicyTests(unittest.TestCase):
    def test_repeated_manifest_pins_fail(self):
        digest = "a" * 64
        pins = tool_policy.read_manifest(
            f"node_version=99.8.7\nnode_sha256={digest}\n"
            'node_url="https://example.test/v${node_version}"'
        )
        self.assertEqual(pins["node_url"], "https://example.test/v99.8.7")
        self.assertEqual(
            list(tool_policy.duplicate_pins(f"node99.8.7-{digest}", pins)),
            ["node_version", "node_sha256"],
        )
        self.assertFalse(list(tool_policy.duplicate_pins("99.8.70", pins)))

    def test_locked_python_package_conflicts_even_at_a_different_version(self):
        pins = tool_policy.read_manifest("Example__Tool_version=99.8.7")
        lock = {"package": [{"name": "example-tool", "version": "2.0"}]}
        (error,) = tool_policy.python_pin_errors(pins, {}, lock)
        self.assertIn("Example__Tool_version", error)
        self.assertIn(str(tool_policy.PYTHON_LOCK), error)

    def test_project_pin_conflicts_before_the_lock_is_updated(self):
        pins = tool_policy.read_manifest(
            "example_tool_version=99.8.7\nexample_range_version=99.8.7"
        )
        project = {
            "dependency-groups": {
                "lint": [
                    {"include-group": "shared"},
                    'Example.Tool[cli] == 2.0; python_version >= "3.11"',
                    "example-range==2.*",
                ],
                "shared": [],
            }
        }
        (error,) = tool_policy.python_pin_errors(pins, project, {})
        self.assertIn("example_tool_version", error)
        self.assertIn(str(tool_policy.PYTHON_PROJECT), error)

    def test_repository_passes_tool_policy(self):
        self.assertEqual(list(tool_policy.repository_errors()), [])

    def test_only_reviewed_exception_data_is_exempt(self):
        for name in ("container-allowlist.json", "exception-registry.toml"):
            self.assertFalse(
                tool_policy.checks_duplicate_pins(Path("scripts/ci") / name)
            )
            self.assertTrue(
                tool_policy.checks_duplicate_pins(Path(".github") / name)
            )
        self.assertTrue(
            tool_policy.checks_duplicate_pins(Path("scripts/ci/other.json"))
        )

    def test_observability_validators_match_chart_image_tags(self):
        pins = {
            f"{component}_version": "99.8.7"
            for component in tool_policy.OBSERVABILITY_VALIDATORS
        }
        chart = """images:
  alloy: example.test/team/alloy:v99.8.7@sha256:abc
  loki: example.test/loki:99.8.7
  prometheus: example.test/prometheus:v99.8.7
"""
        self.assertFalse(list(tool_policy.observability_errors(chart, pins)))
        for component, tool in tool_policy.OBSERVABILITY_VALIDATORS.items():
            with self.subTest(component=component):
                wrong = {**pins, f"{component}_version": "99.8.8"}
                (error,) = tool_policy.observability_errors(chart, wrong)
                self.assertIn(tool, error)
        untagged = chart.replace("/loki:99.8.7", "/loki@sha256:abc")
        self.assertTrue(list(tool_policy.observability_errors(untagged, pins)))

    def test_new_direct_commands_fail_in_repository_sources(self):
        npm = "npm"
        pip = "pip"
        curl = "curl"
        wget = "wget"
        apt = "apt-get"
        apk = "apk"
        gh = "gh"
        cases = (
            (
                ".github/workflows/x.yml",
                f"jobs: {{job: {{steps: [{{run: {npm} --prefix web ci}}]}}}}",
            ),
            (
                ".github/actions/x/action.yml",
                "runs: {using: composite, steps: "
                f"[{{run: {gh} release download}}]}}",
            ),
            ("scripts/nested/new.sh", f"{pip} install package"),
            ("Makefile", f"install:\n\t@{wget} https://example.test/pkg"),
            (
                "Makefile",
                f"fetch:\n\t@{wget} -o /dev/null https://example.test",
            ),
            ("script.sh", f'"{npm}" ci'),
            ("script.sh", f"{curl} -o /dev/null.tar https://example.test"),
            (
                "script.py",
                f'recipe = "{curl} -o out https://example.test/pkg"',
            ),
            ("script.py", f'args = [{npm!r}, "install", "package"]'),
            (
                "deploy/nested/Dockerfile",
                f"RUN {apt} -o Acquire::Retries=2 install -y example",
            ),
            ("deploy/nested/Dockerfile", f'RUN ["{apk}", "add", "example"]'),
            (
                "deploy/nested/Dockerfile",
                f"RUN --network=none <<'SH'\n{pip} install package\nSH",
            ),
            (
                "docs/example.md",
                f"{chr(96) * 3}bash\n{npm} ci\n{chr(96) * 3}\n",
            ),
        )
        for filename, source in cases:
            with self.subTest(filename=filename, source=source):
                sites = list(install_policy.scan(filename, source))
                self.assertEqual(len(sites), 1)
                (error,) = install_policy.ratchet(sites, Counter(), Counter())
                self.assertIn(f"{filename}:", error)
                self.assertIn("belongs in a shared installer", error)

    def test_removal_requires_pruning_the_baseline(self):
        npm = "npm"
        (site,) = install_policy.scan("Dockerfile", f"RUN {npm} ci")
        old = Counter({site[0]: 2})
        (stale,) = install_policy.ratchet([site], old, old)
        self.assertIn("remove stale", stale)
        pruned = Counter({site[0]: 1})
        self.assertEqual(list(install_policy.ratchet([site], pruned, old)), [])
        self.assertEqual(list(install_policy.ratchet([], Counter(), old)), [])

    def test_baseline_cannot_register_a_new_site(self):
        npm = "npm"
        (site,) = install_policy.scan("Dockerfile", f"RUN {npm} ci")
        added = Counter({site[0]: 1})
        (error,) = install_policy.ratchet([site], added, Counter())
        self.assertIn("grew shrink-only", error)

    def test_runtime_probe_and_authorized_installer(self):
        curl = "curl"
        npm = "npm"
        self.assertEqual(
            list(
                install_policy.scan(
                    "check.sh",
                    f"{curl} --fail -o /dev/null https://example.test",
                )
            ),
            [],
        )
        self.assertEqual(
            list(
                install_policy.scan("scripts/ci/install-npm.sh", f"{npm} ci")
            ),
            [],
        )

    def test_runtime_inputs_need_the_manifest_step(self):
        manifest_step = {"id": "ci-tools", "run": tool_policy.VERSION_STEP}
        for tool in ("node", "python"):
            key = f"{tool}-version"
            literal = {"with": {key: "99.8.6"}}
            self.assertTrue(
                list(tool_policy.workflow_runtime_errors([literal]))
            )
            expression = {
                "with": {key: f"${{{{ steps.ci-tools.outputs.{tool} }}}}"}
            }
            self.assertTrue(
                list(tool_policy.workflow_runtime_errors([expression]))
            )
            self.assertFalse(
                list(
                    tool_policy.workflow_runtime_errors(
                        [manifest_step, expression]
                    )
                )
            )

    def test_docker_base_runtime_must_match_manifest(self):
        for tool in ("node", "python"):
            pins = {f"{tool}_version": "99.8.7"}
            with self.subTest(tool=tool):
                self.assertTrue(
                    list(
                        tool_policy.runtime_errors(f"FROM {tool}:99.8.6", pins)
                    )
                )
                self.assertFalse(
                    list(
                        tool_policy.runtime_errors(
                            f"FROM {tool}:99.8.7-slim", pins
                        )
                    )
                )
