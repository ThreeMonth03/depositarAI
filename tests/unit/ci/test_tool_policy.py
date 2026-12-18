"""Fixtures for the single-source CI tool rules."""

import unittest
from pathlib import Path

from scripts.ci import tool_policy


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

    def test_inline_downloads_fail_in_jobs_and_composite_actions(self):
        cases = (
            (".github/workflows/x.yml", "jobs: {test: {steps: RUN}}"),
            (
                ".github/actions/x/action.yml",
                "runs: {using: composite, steps: RUN}",
            ),
        )
        for filename, fixture in cases:
            for command in (
                "curl -o out",
                "wget example.test",
                "gh release download",
            ):
                with self.subTest(filename=filename, command=command):
                    source = fixture.replace("RUN", f"[{{run: {command}}}]")
                    (steps,) = tool_policy.workflow_steps(
                        Path(filename), source
                    )
                    self.assertTrue(list(tool_policy.workflow_errors(steps)))

    def test_runtime_inputs_need_the_manifest_step(self):
        manifest_step = {"id": "ci-tools", "run": tool_policy.VERSION_STEP}
        for tool in ("node", "python"):
            key = f"{tool}-version"
            literal = {"with": {key: "99.8.6"}}
            self.assertTrue(list(tool_policy.workflow_errors([literal])))
            expression = {
                "with": {key: f"${{{{ steps.ci-tools.outputs.{tool} }}}}"}
            }
            self.assertTrue(list(tool_policy.workflow_errors([expression])))
            self.assertFalse(
                list(tool_policy.workflow_errors([manifest_step, expression]))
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
