"""Model release headroom with rendered workload requests and refresh slots."""

import sys
import unittest

import yaml

from tests.unit.deployment.k3s.test_chart import cpu_millicores, helm

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.integration, pytest.mark.dedicated]

ALLOCATABLE_CPU_M = 16_000
# The measured 9,075 mCPU outside the API included 8,000 mCPU in this
# product chart fixture and 1,075 mCPU in other workloads on the node.
OTHER_WORKLOAD_CPU_M = 1_075


def cpu_request(spec):
    return sum(
        cpu_millicores(container["resources"]["requests"]["cpu"])
        for container in spec["template"]["spec"]["containers"]
    )


class RefreshBudgetTests(unittest.TestCase):
    def requests(self, slot):
        rendered = helm(
            "--set-string",
            "storage.className=,cutover.nodeName=fixture,"
            "cutover.publicOrigin=https://office.example.test,"
            f"placement.gpuNodeLabel=,cutover.refreshSlot={slot}",
            "--set",
            "route.enabled=false,cutover.enabled=true,"
            "cutover.gpuEnabled=true,cutover.redisEnabled=true",
        )
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        specs = {
            row["metadata"]["name"]: row["spec"]
            for row in yaml.safe_load_all(rendered.stdout)
            if row and row["kind"] in {"Deployment", "StatefulSet"}
        }
        total = sum(
            cpu_request(spec) * spec["replicas"] for spec in specs.values()
        )
        return total, cpu_request(specs["conversation-api"])

    def test_idle_seed_frees_one_api_request_after_success_and_failure(self):
        seed_requests_m, api_m = self.requests("seed")
        slot_requests_m, slot_api_m = self.requests("0123456789abcdef")
        self.assertEqual(2_000, api_m)
        self.assertEqual(api_m, slot_api_m)
        available_m = ALLOCATABLE_CPU_M - OTHER_WORKLOAD_CPU_M
        for outcome, warm_slots, expected_free_m in (
            ("success", 2, 2_925),
            ("failure", 1, 4_925),
        ):
            with self.subTest(outcome=outcome):
                slot_cpu_m = warm_slots * api_m
                seed_at_one_free_m = available_m - slot_cpu_m - seed_requests_m
                seed_at_zero_free_m = (
                    available_m - slot_cpu_m - slot_requests_m
                )
                self.assertEqual(
                    api_m, seed_at_zero_free_m - seed_at_one_free_m
                )
                self.assertEqual(expected_free_m, seed_at_zero_free_m)
