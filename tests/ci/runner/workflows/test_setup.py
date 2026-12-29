"""Check workflow checkout, installer and fixture setup."""

from __future__ import annotations

import unittest

import yaml

from .fixtures import (
    ROOT,
    WORKFLOWS,
    setup_commands,
    workflow_job_steps,
    workflow_jobs,
)


class WorkflowSyntaxTests(unittest.TestCase):
    def test_the_main_alert_runs_only_code_of_main(self):
        source = (WORKFLOWS / "issue-reports.yml").read_text()
        workflow = yaml.load(source, yaml.BaseLoader)
        self.assertEqual({"workflow_run"}, workflow["on"].keys())
        self.assertEqual({}, yaml.safe_load(source)["permissions"])
        job = workflow["jobs"]["main-alert"]
        self.assertEqual(
            {"actions": "read", "issues": "write"}, job["permissions"]
        )
        checkout, report = job["steps"]
        self.assertEqual("${{ github.sha }}", checkout["with"]["ref"])
        self.assertEqual("bash scripts/ci/ci.sh main-alert", report["run"])
        watched = workflow["on"]["workflow_run"]["workflows"]
        unattended = set()
        for path in WORKFLOWS.glob("*.yml"):
            other = yaml.load(path.read_text(), yaml.BaseLoader)
            if {"push", "schedule"} & set(other["on"]):
                unattended.add(other["name"])
        self.assertEqual(unattended, set(watched))

    def test_each_specialist_gate_asks_about_its_own_job(self):
        gates = {
            job: step["run"]
            for job, steps in workflow_job_steps("ci").items()
            for step in steps
            if step.get("id") == "scope"
        }
        self.assertEqual(3, len(gates))
        for job, command in gates.items():
            self.assertIn(' "$GITHUB_JOB" ', command, job)

    def test_the_catalog_recipe_check_compares_with_the_pr_base(self):
        (step,) = (
            step
            for step in workflow_job_steps("ci")["lint"]
            if step.get("id") == "catalog-recipe"
        )
        self.assertEqual("github.event_name == 'pull_request'", step["if"])
        self.assertEqual("${{ github.sha }}", step["env"]["CI_HEAD_SHA"])
        self.assertIn(
            "github.event.pull_request.base.sha", step["env"]["CI_BASE_SHA"]
        )

    def test_compose_jobs_share_the_pinned_installer(self) -> None:
        installer = (
            "sudo bash scripts/ci/install/install-tool.sh compose "
            "/usr/local/lib/docker/cli-plugins"
        )
        users = {
            job
            for job, steps in workflow_job_steps("ci").items()
            if installer in setup_commands(steps)
        }
        self.assertEqual({"website-suites"}, users)

    def test_hosted_ci_image_product_tests_run_as_ci(self) -> None:
        jobs = workflow_job_steps("ci")
        for job in ("core-tests", "k3s-offline"):
            with self.subTest(job=job):
                (step,) = (
                    step
                    for step in jobs[job]
                    if step.get("run", "").startswith("bash scripts/ci/ci.sh")
                )
                self.assertEqual(
                    "bash scripts/ci/runner/run-as-ci-user.sh "
                    "python-coverage {0}",
                    step["shell"],
                )

    def test_public_entry_suites_install_engine_on_the_system_socket(self):
        steps = workflow_job_steps("ci")["website-suites"]
        self.assertIn(
            'bash scripts/ci/install/install-test-engine.sh "$RUNNER_TEMP"',
            setup_commands(steps),
        )
        installer = (
            ROOT / "scripts/ci/install/install-test-engine.sh"
        ).read_text()
        self.assertIn('"$docker_cli_url" "$docker_cli_sha256"', installer)
        self.assertIn(
            "docker -H unix:///var/run/docker.sock version", installer
        )
        stop = installer.index("systemctl stop docker.socket")
        install = installer.index("sudo dpkg -i")
        containerd = installer.index("systemctl restart containerd.service")
        docker = installer.index("systemctl restart docker.service")
        reset = installer.index("systemctl reset-failed docker.socket")
        self.assertLess(containerd, reset)
        self.assertLess(reset, docker)
        self.assertLess(installer.index("for attempt in"), reset)
        self.assertLess(stop, install)
        self.assertLess(install, containerd)
        self.assertLess(containerd, docker)


class CiWorkflowTests(unittest.TestCase):
    def test_every_check_tests_the_commit_of_the_event(self):
        for name in ("ci", "ci-image", "verify-main-tree"):
            for job, steps in workflow_job_steps(name).items():
                with self.subTest(workflow=name, job=job):
                    checkouts = [
                        step["with"]
                        for step in steps
                        if step.get("uses", "").startswith("actions/checkout@")
                    ]
                    for options in checkouts:
                        self.assertEqual("${{ github.sha }}", options["ref"])
                        self.assertIs(options["persist-credentials"], False)
                    checks = "bash scripts/ci/ci.sh" in str(steps)
                    self.assertTrue(checkouts or not checks)

    def test_website_suites_use_the_same_run_fixture_artifact(self):
        jobs = workflow_jobs("ci")
        fixture = "needs.website-fixture.outputs"
        self.assertEqual(
            "${{ steps.scope.outputs.run }}",
            jobs["website-fixture"]["outputs"]["affected"],
        )
        suites = jobs["website-suites"]
        self.assertEqual(f"{fixture}.affected == 'true'", suites["if"])
        steps = suites["steps"]
        (download,) = (
            index
            for index, step in enumerate(steps)
            if "download-artifact" in step.get("uses", "")
        )
        self.assertEqual(
            f"${{{{ {fixture}.image_artifact }}}}",
            steps[download]["with"]["name"],
        )
        (check,) = (
            index
            for index, step in enumerate(steps)
            if "CI_WEB_FIXTURE_ATTEMPT" in step.get("env", {})
        )
        self.assertLess(download, check)
