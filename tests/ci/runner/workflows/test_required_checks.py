"""Check how required jobs handle skipped and failed dependencies."""

from __future__ import annotations

import os
import re
import subprocess
import unittest
from itertools import product

from tests.support.ci_workflow import workflow_program

from .fixtures import (
    DRAFT_GATE,
    PR_ACTIVITY_TYPES,
    ROOT,
    job_ancestors,
    job_needs,
    pull_request_workflows,
    workflow_jobs,
)

# GitHub code scanning reports the other required checks, CodeQL and Trivy.
REQUIRED_CHECKS = {
    "validate": "ci",
    "private-website": "ci",
    "k3s-offline": "ci",
    "observability-offline": "ci",
    "Check work description": "contribution",
    "Build reader handbook": "ci",
    "Container image security": "container-images",
    "Copy-paste ratchet": "ci",
}
NEEDED_VALUE = re.compile(
    r"\$\{\{ (?:join\()?needs\.(\*|[\w-]+)\.([\w.]+)\)? \}\}"
)


def required_check(name):
    """Find the workflow job that reports a required check when ready."""
    names = (name, f"|| '{name}' }}}}")
    (job,) = (
        job
        for key, job in workflow_jobs(REQUIRED_CHECKS[name]).items()
        if job.get("name", key).endswith(names)
    )
    return job


def accepts(job, results, *, event="pull_request", outputs=None):
    """Run the step of a required check that reads the earlier jobs."""
    (step,) = (
        step for step in job["steps"] if ".result" in str(step.get("env", {}))
    )
    assert step.get("if", "always()") == "always()"
    assert "continue-on-error" not in step

    def value(match):
        need, field = match.groups()
        if need == "*":
            return ", ".join(results.values())
        if field == "result":
            return results[need]
        return (outputs or {}).get(field.removeprefix("outputs."), "")

    environment = {
        name: NEEDED_VALUE.sub(value, text)
        for name, text in step["env"].items()
    }
    return not subprocess.run(
        ["bash", "-e", "-c", workflow_program(step["run"])],
        cwd=ROOT,
        env={**os.environ, "GITHUB_EVENT_NAME": event, **environment},
        capture_output=True,
        timeout=20,
        check=False,
    ).returncode


class WorkflowSyntaxTests(unittest.TestCase):
    def test_ci_aggregates_keep_required_names_when_ready(self) -> None:
        jobs = workflow_jobs("ci")
        for name in ("validate", "private-website"):
            with self.subTest(job=name):
                self.assertEqual(
                    "${{ github.event.pull_request.draft && "
                    f"'{name} (draft)' || '{name}'" + " }}",
                    jobs[name]["name"],
                )

    def test_required_checks_run_and_reject_a_failed_job_before_them(self):
        pr_workflows = {
            name: options
            for name, event, options, _ in pull_request_workflows()
            if event == "pull_request"
        }
        for check, workflow in REQUIRED_CHECKS.items():
            options = pr_workflows[f"{workflow}.yml"]
            self.assertEqual({"types"}, options.keys())
            self.assertLessEqual({*PR_ACTIVITY_TYPES}, {*options["types"]})
            job = required_check(check)
            needs = job_needs(job)
            gate = f"always() && {DRAFT_GATE}" if needs else DRAFT_GATE
            self.assertTrue(job["if"].startswith(gate))
            if not needs:
                continue
            passed = dict.fromkeys(needs, "success")
            affected = {"affected": "true"}
            self.assertTrue(accepts(job, passed, outputs=affected))
            for need, outcome in product(needs, ("failure", "cancelled")):
                with self.subTest(check=check, need=need, outcome=outcome):
                    results = {**passed, need: outcome}
                    self.assertFalse(accepts(job, results, outputs=affected))

    def test_validate_accepts_only_a_skipped_coverage_job(self):
        job = required_check("validate")
        passed = dict.fromkeys(job_needs(job), "success")
        for event in ("pull_request", "push", "schedule"):
            full = event == "pull_request"
            expected = {**passed, "python-coverage": "skipped"}
            self.assertEqual(not full, accepts(job, expected, event=event))
            ready = passed if full else expected
            for need in passed.keys() - {"python-coverage"}:
                with self.subTest(event=event, need=need):
                    results = {**ready, need: "skipped"}
                    self.assertFalse(accepts(job, results, event=event))

    def test_scans_may_be_skipped_only_without_a_selected_image(self):
        job = required_check("Container image security")
        passed = dict.fromkeys(job_needs(job), "success")
        matrices = (("scan", "images"), ("release-images", "releases"))
        for (need, output), images, result in product(
            matrices,
            ("[]", "", '[{"name":"web"}]'),
            ("skipped", "cancelled", "failure"),
        ):
            with self.subTest(need=need, images=images, result=result):
                outputs = {"images": "[]", "releases": "[]", output: images}
                self.assertEqual(
                    (images, result) == ("[]", "skipped"),
                    accepts(job, {**passed, need: result}, outputs=outputs),
                )
        for need in ("inventory", "chart-config"):
            with self.subTest(need=need):
                results = {**passed, need: "skipped"}
                self.assertFalse(accepts(job, results))

    def test_only_an_unaffected_pull_request_may_skip_the_website_suites(self):
        job = required_check("private-website")
        passed = dict.fromkeys(job_needs(job), "success")
        suites = ("website-suites", "website-browser")
        for event, affected, *results in product(
            ("pull_request", "push"),
            ("true", "false", ""),
            ("success", "skipped"),
            ("success", "skipped"),
        ):
            case = (event, affected, *results)
            with self.subTest(case=case):
                self.assertEqual(
                    case
                    in {
                        ("pull_request", "true", "success", "success"),
                        ("push", "true", "success", "success"),
                        ("pull_request", "false", "skipped", "success"),
                    },
                    accepts(
                        job,
                        {**passed, **dict(zip(suites, results, strict=True))},
                        event=event,
                        outputs={"affected": affected},
                    ),
                )

    def test_no_selected_check_can_be_skipped_or_ignored(self):
        conditions = {
            "github.event_name == 'pull_request'",
            # A pull request may leave these scopes unchanged.
            "steps.scope.outputs.run != 'false'",
        }
        for name, job in workflow_jobs("ci").items():
            self.assertNotIn("continue-on-error", job)
            for step in job.get("steps", []):
                if not step.get("run", "").startswith("bash scripts/ci/ci.sh"):
                    continue
                with self.subTest(job=name, step=step["name"]):
                    self.assertNotIn("continue-on-error", step)
                    self.assertIn(step.get("if"), {None, *conditions})


class CiWorkflowTests(unittest.TestCase):
    def test_a_required_check_waits_for_every_job(self):
        jobs = workflow_jobs("ci")
        advisory = {"python-audit", "dependency-review"}
        waited = set()
        for key, job in jobs.items():
            if any(name in job.get("name", key) for name in REQUIRED_CHECKS):
                waited |= {key} | job_ancestors(jobs, key)
        self.assertEqual(jobs.keys() - advisory, waited)
