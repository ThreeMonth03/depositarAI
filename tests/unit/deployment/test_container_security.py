import os
import subprocess
import sys
import unittest
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SELECTED = '[{"name":"web"}]'


class ContainerSecurityTests(unittest.TestCase):
    def run_check(self, mode, **overrides):
        env = {
            **os.environ,
            "INVENTORY_RESULT": "success",
            "CHART_RESULT": "success",
            "SCAN_RESULT": "success",
            "SELECTED_IMAGES": SELECTED,
            **overrides,
        }
        return subprocess.run(
            [sys.executable, "-B", "scripts/ci/container_security.py", mode],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

    def test_aggregate_requires_inventory_and_chart_success(self):
        for job, outcome in product(
            ("INVENTORY_RESULT", "CHART_RESULT"),
            ("failure", "cancelled", "skipped", ""),
        ):
            with self.subTest(job=job, outcome=outcome):
                results = {
                    "INVENTORY_RESULT": "success",
                    "CHART_RESULT": "success",
                    job: outcome,
                }
                result = self.run_check("aggregate", **results)
                self.assertEqual(1, result.returncode, result.stderr)
                self.assertEqual(
                    f"::error::Inventory result is "
                    f"{results['INVENTORY_RESULT']} and chart scan result is "
                    f"{results['CHART_RESULT']}. Inspect those jobs for "
                    "details.\n",
                    result.stdout,
                )

    def test_both_modes_check_the_image_matrix(self):
        cases = (
            ("success", SELECTED, 0),
            ("skipped", "[]", 0),
            ("skipped", SELECTED, 1),
            ("skipped", "", 1),
            ("failure", SELECTED, 1),
            ("failure", "[]", 1),
            ("cancelled", SELECTED, 1),
            ("cancelled", "[]", 1),
            ("", SELECTED, 1),
        )
        for mode, (scan, images, status) in product(
            ("aggregate", "publish"), cases
        ):
            with self.subTest(mode=mode, scan=scan, images=images):
                result = self.run_check(
                    mode, SCAN_RESULT=scan, SELECTED_IMAGES=images
                )
                messages = {
                    "aggregate": f"::error::Image matrix result is {scan}. ",
                    "publish": "::error::Image matrix did not pass. ",
                }
                expected = (
                    messages[mode]
                    + "Inspect the Trivy image jobs for details.\n"
                    if status
                    else ""
                )
                self.assertEqual(status, result.returncode, result.stderr)
                self.assertEqual(expected, result.stdout)

    def test_aggregate_reports_both_errors(self):
        result = self.run_check(
            "aggregate", INVENTORY_RESULT="failure", SCAN_RESULT="cancelled"
        )
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual(
            "::error::Inventory result is failure and chart scan result is "
            "success. Inspect those jobs for details.\n"
            "::error::Image matrix result is cancelled. "
            "Inspect the Trivy image jobs for details.\n",
            result.stdout,
        )
