"""Check image selection, publication and scan reporting."""

from __future__ import annotations

import re
import unittest

import yaml

from tests.support.ci_workflow import workflow_program

from .fixtures import DRAFT_GATE, ROOT, WORKFLOWS, workflow_jobs

SARIF_UPLOAD_GATE = (
    "(github.event_name != 'push' || needs.inventory.outputs.images != '[]' "
    "|| needs.inventory.outputs.releases != '[]')"
)


def workflow_job_sources(source):
    """Return the YAML text of each job, by job name."""
    return {
        match[1]: match[2]
        for match in re.finditer(
            r"(?m)^  ([a-z][a-z0-9-]*):\n(.*?)(?=^  [a-z][a-z0-9-]*:|\Z)",
            source.split("\njobs:\n", 1)[1],
            re.S,
        )
    }


class WorkflowSyntaxTests(unittest.TestCase):
    def test_main_push_scans_only_images_with_changed_inputs(self) -> None:
        jobs = workflow_jobs("container-images")
        inventory_job = jobs["inventory"]
        self.assertEqual("main-mode", inventory_job["needs"])
        self.assertEqual(DRAFT_GATE, inventory_job["if"])
        inventory = inventory_job["steps"]
        self.assertIn(
            "github.event.before", inventory[1]["env"]["CI_BASE_SHA"]
        )
        self.assertEqual(
            "${{ github.event_name == 'push' && "
            "needs.main-mode.outputs.mode != 'light' }}",
            inventory[1]["env"]["CI_FULL_MAIN"],
        )
        self.assertIn(
            "'Changed image inventory' || 'inventory'",
            jobs["inventory"]["name"],
        )
        self.assertEqual(
            "github.event_name != 'pull_request'", inventory[2]["if"]
        )
        (retain,) = inventory[3:]
        self.assertTrue(
            retain["if"].startswith("github.event_name == 'pull_request'")
        )
        self.assertIn(SARIF_UPLOAD_GATE, jobs["publish"]["if"])

    def test_only_a_main_push_can_publish_a_scanned_image(self) -> None:
        jobs = workflow_jobs("container-images")
        writers = {
            name
            for name, job in jobs.items()
            if job.get("permissions", {}).get("packages") == "write"
        }
        self.assertEqual({"release-images"}, writers)
        release, scan = jobs["release-images"], jobs["scan"]
        self.assertEqual(
            "github.event_name == 'push' && github.ref == 'refs/heads/main' "
            "&& needs.inventory.outputs.releases != '[]'",
            release["if"],
        )
        self.assertEqual("inventory", release["needs"])
        self.assertFalse(release["strategy"]["fail-fast"])
        self.assertEqual(
            {
                "group": "release-${{ matrix.name }}-${{ matrix.recipe }}",
                "queue": "max",
            },
            release["concurrency"],
        )
        self.assertEqual(scan["steps"], release["steps"])
        *_, gate, publish, sign = release["steps"]
        self.assertEqual("bash scripts/ci/ci.sh scan-gate", gate["run"])
        self.assertEqual(
            "bash scripts/ci/ci.sh release-publish", publish["run"]
        )
        # Without a status function, every earlier step must have passed.
        self.assertEqual(
            "github.event_name == 'push' && matrix.recipe != ''",
            publish["if"],
        )
        self.assertEqual("steps.publish.outputs.digest != ''", sign["if"])
        self.assertEqual(
            {
                "subject-name": (
                    "ghcr.io/threemonth03/depositarai-${{ matrix.name }}"
                ),
                "subject-digest": "${{ steps.publish.outputs.digest }}",
                "push-to-registry": True,
                "create-storage-record": False,
            },
            sign["with"],
        )
        token = {
            step["run"].split()[-1]
            for step in release["steps"]
            if "GITHUB_TOKEN" in step.get("env", {})
        }
        self.assertEqual({"release-publish"}, token)
        self.assertNotIn("github.token", str(release["env"]))

    def test_image_matrix_only_runs_when_images_are_selected(self) -> None:
        scan = workflow_jobs("container-images")["scan"]
        self.assertEqual("inventory", scan["needs"])
        self.assertEqual(
            f"{DRAFT_GATE} && needs.inventory.outputs.images != '[]'",
            scan["if"],
        )
        self.assertFalse(scan["strategy"]["fail-fast"])
        self.assertFalse(scan.get("continue-on-error", False))

    def test_steps_that_read_a_built_image_run_only_after_a_build(self):
        # A scheduled run scans published images and builds nothing for them.
        conditions = {
            step["name"]: step.get("if", "").split(" && ")
            for step in workflow_jobs("container-images")["scan"]["steps"]
            if step.get("run", "").endswith((" scan-build", " scan-extractor"))
        }
        self.assertEqual(2, len(conditions))
        for name, condition in conditions.items():
            with self.subTest(step=name):
                self.assertIn("matrix.dockerfile != ''", condition)

    def test_container_image_security_requires_the_selected_scans(self):
        workflow = ROOT / ".github/workflows/container-images.yml"
        jobs = workflow_job_sources(workflow.read_text())
        aggregate = jobs["container-image-security"]
        self.assertIn("name: Container image security", aggregate)
        self.assertIn(
            "needs: [inventory, chart-config, scan, release-images]", aggregate
        )
        self.assertIn(
            f"if: always() && {DRAFT_GATE}",
            aggregate,
        )
        (_, require) = workflow_jobs("container-images")[
            "container-image-security"
        ]["steps"]
        self.assertEqual(
            {
                "INVENTORY_RESULT": "${{ needs.inventory.result }}",
                "CHART_RESULT": "${{ needs.chart-config.result }}",
                "SCAN_RESULT": "${{ needs.scan.result }}",
                "SELECTED_IMAGES": "${{ needs.inventory.outputs.images }}",
                "RELEASE_RESULT": "${{ needs.release-images.result }}",
                "RELEASE_IMAGES": "${{ needs.inventory.outputs.releases }}",
            },
            require["env"],
        )
        self.assertIn(
            "run: bash scripts/ci/ci.sh container-image-security\n",
            aggregate,
        )

    def test_sarif_publisher_uploads_prepared_reports_then_checks_result(self):
        source = (WORKFLOWS / "container-images.yml").read_text()
        workflow = yaml.load(source, yaml.BaseLoader)
        self.assertEqual({"contents": "read"}, workflow["permissions"])
        jobs = workflow["jobs"]
        publisher = jobs["publish"]
        self.assertEqual(
            {"contents": "read", "security-events": "write"},
            publisher["permissions"],
        )
        self.assertEqual(
            ["inventory", "container-image-security"], publisher["needs"]
        )
        self.assertEqual(
            f"{DRAFT_GATE} && "
            "!cancelled() && needs.inventory.result == 'success' && "
            f"{SARIF_UPLOAD_GATE}",
            publisher["if"],
        )
        checkout, download, partition, primary, overflow, check = publisher[
            "steps"
        ]
        self.assertRegex(checkout["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        self.assertEqual("false", checkout["with"]["persist-credentials"])
        self.assertRegex(
            download["uses"], r"^actions/download-artifact@[0-9a-f]{40}$"
        )
        self.assertEqual("container-sarif-*", download["with"]["pattern"])
        self.assertEqual("partition", partition["id"])
        self.assertEqual(
            "bash scripts/ci/ci.sh partition-container-sarif", partition["run"]
        )
        self.assertEqual(
            download["with"]["path"], partition["env"]["REPORT_DIR"]
        )

        for upload in (primary, overflow):
            self.assertRegex(
                upload["uses"],
                r"^github/codeql-action/upload-sarif@[0-9a-f]{40}$",
            )
        self.assertNotIn("if", primary)
        self.assertEqual(
            "${{ runner.temp }}/container-primary.sarif",
            primary["with"]["sarif_file"],
        )
        self.assertEqual(
            "steps.partition.outputs.overflow == 'true'", overflow["if"]
        )
        self.assertEqual(
            "${{ runner.temp }}/container-overflow.sarif",
            overflow["with"]["sarif_file"],
        )

        self.assertEqual(
            "${{ needs.container-image-security.result }}",
            check["env"]["SECURITY_RESULT"],
        )
        self.assertNotIn("if", check)
        self.assertNotIn("continue-on-error", check)
        self.assertNotIn("continue-on-error", publisher)
        self.assertEqual('test "$SECURITY_RESULT" = success', check["run"])

        retain_skipped = jobs["inventory"]["steps"][-1]
        self.assertEqual(
            "container-sarif-skipped", retain_skipped["with"]["name"]
        )
        self.assertTrue(retain_skipped["with"]["path"].endswith(".sarif"))

        retain, raw, gate, *_ = jobs["scan"]["steps"][-5:]
        self.assertTrue(
            retain["with"]["name"].startswith("container-sarif-image-")
        )
        self.assertTrue(retain["with"]["path"].endswith(".sarif"))
        self.assertTrue(raw["with"]["name"].startswith("container-scan-"))
        self.assertIn("container_scan gate", workflow_program(gate["run"]))
        self.assertNotIn("continue-on-error", gate)
