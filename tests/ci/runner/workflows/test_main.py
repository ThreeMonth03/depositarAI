"""Check push verification, light runs and nightly schedules."""

from __future__ import annotations

import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts.ci.runner import ci_image_scope

from .fixtures import (
    DRAFT_GATE,
    ROOT,
    WORKFLOWS,
    job_ancestors,
    job_needs,
    workflow_jobs,
)

FULL_PUSH_GATE = (
    "(github.event_name != 'push' || needs.main-mode.outputs.mode != 'light')"
)
FULL_PUSH_WORKFLOWS = ci_image_scope.FULL_PUSH_WORKFLOWS


class WorkflowSyntaxTests(unittest.TestCase):
    def test_full_and_light_workflows_trigger_on_main_push(self) -> None:
        install = yaml.load(
            (WORKFLOWS / "install.yml").read_text(), yaml.BaseLoader
        )
        self.assertEqual({"tags": ["v*"]}, install["on"].get("push"))
        push = set()
        for path in WORKFLOWS.glob("*.yml"):
            workflow = yaml.load(path.read_text(), yaml.BaseLoader)
            if "push" in workflow["on"] and path.stem != "install":
                push.add(path.stem)
                self.assertEqual(["main"], workflow["on"]["push"]["branches"])
        self.assertEqual(
            {"main-push", "container-images", "handbook"}
            | FULL_PUSH_WORKFLOWS,
            push,
        )

    def test_full_main_jobs_use_shared_push_mode(self) -> None:
        for name in FULL_PUSH_WORKFLOWS | {"container-images"}:
            jobs = workflow_jobs(name)
            mode = jobs.pop("main-mode")
            self.assertNotIn("if", mode)
            self.assertEqual(
                "./.github/workflows/verify-main-tree.yml", mode["uses"]
            )
            for job, definition in jobs.items():
                with self.subTest(workflow=name, job=job):
                    if name != "container-images":
                        self.assert_full_main_job(job, definition)

    def assert_full_main_job(self, job, definition):
        condition = definition.get("if", "")
        needs = job_needs(definition)
        if job == "dependency-review":
            self.assertIn("github.event_name == 'pull_request'", condition)
        elif condition.startswith("always() && "):
            self.assertIn("main-mode", needs)
            self.assertEqual(
                f"always() && {DRAFT_GATE} && {FULL_PUSH_GATE}", condition
            )
        elif needs == ["main-mode"]:
            self.assertEqual(f"{DRAFT_GATE} && {FULL_PUSH_GATE}", condition)
        else:
            self.assertTrue(needs)
            self.assertNotRegex(
                condition, r"\b(always|cancelled|failure|success)\("
            )

    def test_light_runs_skip_only_verified_jobs(self) -> None:
        source = (
            ROOT / "scripts/ci/github/tested-before-merge.sh"
        ).read_text()
        (names,) = re.findall(r"(?ms)^checks=\((.*?)\)$", source)
        checks = shlex.split(names)
        self.assertIn("Container image security", checks)
        checks.remove("Container image security")
        jobs = workflow_jobs("ci")
        verified = {"main-mode"}
        for check in checks:
            (job,) = (
                key
                for key, job in jobs.items()
                if job.get("name", key).endswith((check, f"|| '{check}' }}}}"))
            )
            verified |= {job} | job_ancestors(jobs, job)
        self.assertEqual({"dependency-review"}, jobs.keys() - verified)

    def test_push_mode_callers_use_the_shared_verifier(self) -> None:
        for name in FULL_PUSH_WORKFLOWS | {"container-images"}:
            with self.subTest(workflow=name):
                caller = workflow_jobs(name)["main-mode"]
                self.assertEqual(
                    "./.github/workflows/verify-main-tree.yml", caller["uses"]
                )
                self.assertNotIn("with", caller)

    def test_one_workflow_always_publishes_the_ci_image_for_main(self) -> None:
        jobs = workflow_jobs("main-push")
        self.assertEqual({"prepare-ci-image"}, jobs.keys())
        publisher = jobs["prepare-ci-image"]
        # No condition and no earlier job can skip the publication.
        for key in ("if", "needs", "continue-on-error"):
            self.assertNotIn(key, publisher)
        self.assertIs(publisher["with"]["allow-publish"], True)
        source = (WORKFLOWS / "main-push.yml").read_text()
        self.assertIn("  cancel-in-progress: false\n", source)
        # Pushes, nightly runs and manual runs wait for that image.
        self.assertEqual(
            {
                "wait-for-image": "${{ github.ref == 'refs/heads/main' }}",
                "allow-publish": (
                    "${{ github.event_name == 'pull_request' && github.event."
                    "pull_request.head.repo.full_name == github.repository }}"
                ),
            },
            workflow_jobs("ci")["prepare-ci-image"]["with"],
        )

    def test_light_mode_needs_a_successful_verification(self) -> None:
        proof = workflow_jobs("verify-main-tree")["verify-main-tree"]
        step = next(
            step for step in proof["steps"] if step.get("id") == "verify"
        )
        self.assertEqual("bash scripts/ci/ci.sh verify-main-tree", step["run"])
        self.assertEqual(
            {
                "GH_REPO": "${{ github.repository }}",
                "GH_TOKEN": "${{ github.token }}",
            },
            step["env"],
        )
        self.assertNotIn("if", proof)
        for gate in (proof, step):
            self.assertNotIn("continue-on-error", gate)

    def test_main_mode_returns_full_without_verification_outside_main_pushes(
        self,
    ) -> None:
        verifier = workflow_jobs("verify-main-tree")["verify-main-tree"]
        fallback, checkout, verify = verifier["steps"]
        self.assertEqual("fallback", fallback["id"])
        self.assertEqual(
            "github.event_name != 'push' || github.ref != 'refs/heads/main'",
            fallback["if"],
        )
        for step in (checkout, verify):
            self.assertEqual(
                "github.event_name == 'push' && "
                "github.ref == 'refs/heads/main'",
                step["if"],
            )
        self.assertEqual(
            "${{ steps.verify.outputs.mode || steps.fallback.outputs.mode }}",
            verifier["outputs"]["mode"],
        )
        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch) / "output"
            subprocess.run(
                ["bash", "-ec", fallback["run"]],
                cwd=scratch,
                env={"GITHUB_OUTPUT": str(output)},
                check=True,
                timeout=5,
            )
            self.assertEqual("mode=full\n", output.read_text())

    def test_nightly_starts_the_full_main_graph(self) -> None:
        for name in ("ci", "container-images"):
            with self.subTest(workflow=name):
                path = WORKFLOWS / f"{name}.yml"
                workflow = yaml.load(path.read_text(), yaml.BaseLoader)
                triggers = workflow["on"]
                self.assertIn("schedule", triggers)
                cron = (
                    "31 */6 * * *"
                    if name == "container-images"
                    else "31 0 * * *"
                )
                self.assertIn({"cron": cron}, triggers["schedule"])
                self.assertNotIn("pull_request_target", triggers)
                self.assertIn("workflow_dispatch", triggers)
