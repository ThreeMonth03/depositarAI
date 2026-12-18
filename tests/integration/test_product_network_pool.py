"""Prove explicit IPAM and ownership-based retirement on a Docker daemon."""

import json
import os
import subprocess
import sys
import unittest
from ipaddress import IPv4Network
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from search.operations.deployment import teardown
from search.operations.doctor import PROBE_IMAGE
from search.operations.shared import network_pool

pytestmark = [
    pytest.mark.integration,
    pytest.mark.host_runtime,
    pytest.mark.docker_daemon,
]

_BUSY = Path.home() / ".config/depositarai/site-busy"
_HOSTED = os.environ.get("GITHUB_ACTIONS") == "true"


@unittest.skipUnless(
    _HOSTED or os.environ.get("DEPOSITAR_TEST_NETWORK_POOL") == "1",
    "set DEPOSITAR_TEST_NETWORK_POOL=1 to exercise isolated CPU Docker",
)
class ProductNetworkPoolTests(unittest.TestCase):
    def setUp(self):
        self.project = "networktest-" + uuid4().hex
        self.research = self.project + "-research"
        self.name = self.project + "_website"
        temporary = TemporaryDirectory(prefix="product-network-test-")
        self.addCleanup(temporary.cleanup)
        config = Path(temporary.name) / "compose.json"
        self.plan = {
            "name": self.project,
            "services": {
                "website": {
                    "image": PROBE_IMAGE,
                    "command": ["sleep", "120"],
                    "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
                    "networks": ["website"],
                }
            },
            "networks": {"website": {"name": self.name, "internal": True}},
        }
        config.write_text(json.dumps(self.plan))
        self.compose = [
            "compose",
            "--project-name",
            self.project,
            "--file",
            str(config),
        ]
        network_pool.require_local_daemon(self.call)
        if self.docker(
            ["image", "inspect", PROBE_IMAGE], check=False
        ).returncode:
            if _HOSTED:
                subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "scripts/ci/registry.py",
                        "pull",
                        PROBE_IMAGE,
                    ],
                    timeout=260,
                    check=True,
                )
            else:
                self.docker(["pull", PROBE_IMAGE], timeout=180)
        self.assertEqual(
            "",
            self.call(
                ["network", "ls", "--quiet", "--filter", f"name={self.name}"]
            ).strip(),
        )
        self.addCleanup(self._cleanup)

    def docker(self, args, *, timeout=45, check=True):
        if _BUSY.exists():
            self.skipTest("site-busy prohibits Docker commands")
        return self._docker(args, timeout=timeout, check=check)

    @staticmethod
    def _docker(args, *, timeout=45, check=True):
        result = subprocess.run(
            ["docker", *args],
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if check and result.returncode:
            raise ValueError(
                "isolated Docker command failed: " + result.stderr[:500]
            )
        return result

    def _owned(self, list_args, project):
        return self._docker(
            [
                *list_args,
                "--filter",
                f"label=com.docker.compose.project={project}",
            ]
        ).stdout.splitlines()

    def _cleanup(self):
        # Admission may have closed after startup. Cleanup only addresses
        # IDs carrying the exact labels of this test's random projects.
        containers = ["ps", "--all", "--quiet", "--no-trunc"]
        networks = ["network", "ls", "--quiet", "--no-trunc"]
        for project in (self.research, self.project):
            ids = self._owned(containers, project)
            if ids:
                self._docker(["rm", "--force", *ids], check=False)
        ids = self._owned(networks, self.project)
        if ids:
            self._docker(["network", "rm", *ids], check=False)
        self.assertEqual([], self._owned(containers, self.research))
        self.assertEqual([], self._owned(containers, self.project))
        self.assertEqual([], self._owned(networks, self.project))

    def call(self, args, *, timeout=45):
        return self.docker(args, timeout=timeout).stdout

    def call_bytes(self, args, *, timeout=45):
        return self.call(args, timeout=timeout).encode()

    def test_legacy_compose_reuses_explicit_bridge_until_owned_retirement(
        self,
    ):
        before = network_pool.capacity(self.call)
        with network_pool.provision(self.call, self.plan):
            self.call([*self.compose, "up", "--detach", "--pull", "never"])
        (row,) = json.loads(self.call(["network", "inspect", self.name]))
        subnet = IPv4Network(row["IPAM"]["Config"][0]["Subnet"])
        self.assertEqual(28, subnet.prefixlen)
        self.assertTrue(subnet.subnet_of(network_pool.product_pool()))
        used = network_pool.capacity(self.call)
        self.assertEqual(before["docker_default"], used["docker_default"])
        self.assertEqual(
            before["product"]["remaining"] - 1, used["product"]["remaining"]
        )

        other = self.project + "-conflict"
        collision = {
            "name": other,
            "networks": {
                "overlap": {
                    "name": other + "_overlap",
                    "ipam": {"config": [{"subnet": str(subnet)}]},
                }
            },
        }
        with self.assertRaisesRegex(
            network_pool.NetworkPoolError, "^network_subnet_conflict$"
        ):
            with network_pool.provision(self.call, collision):
                self.fail("admitted an overlapping bridge")

        self.call(
            [
                *self.compose,
                "up",
                "--detach",
                "--pull",
                "never",
                "--force-recreate",
            ]
        )
        self.assertEqual(
            row["Id"],
            self.call(
                ["network", "inspect", "--format", "{{.Id}}", self.name]
            ).strip(),
        )
        research = self._create_research_container()
        self._assert_retirement_refuses_research()
        self.call(["start", "--attach", research])
        self.assertEqual(
            "exited",
            self.call(
                ["inspect", "--format", "{{.State.Status}}", research]
            ).strip(),
        )
        self._assert_retirement_refuses_research()
        self.call(["rm", research])
        result = self._retire()
        self.assertEqual([row["Id"]], result["network_ids"])
        self.assertEqual(before, network_pool.capacity(self.call))

    def _create_research_container(self):
        return self.call(
            [
                "create",
                "--pull",
                "never",
                "--network",
                self.name,
                "--label",
                f"com.docker.compose.project={self.research}",
                "-e",
                "NVIDIA_VISIBLE_DEVICES=void",
                PROBE_IMAGE,
                "true",
            ]
        ).strip()

    def _retire(self):
        return teardown._remove_project(
            SimpleNamespace(call=self.call_bytes),
            self.project,
            networks={self.name},
            max_containers=1,
        )

    def _assert_retirement_refuses_research(self):
        with self.assertRaisesRegex(
            teardown.TeardownError, "^teardown_network_shared$"
        ):
            self._retire()
        self.assertEqual(
            "running",
            self.call([*self.compose, "ps", "--format", "{{.State}}"]).strip(),
        )

    def test_owned_cleanup_runs_when_admission_becomes_busy(self):
        with network_pool.provision(self.call, self.plan):
            self.call([*self.compose, "up", "--detach", "--pull", "never"])
        self._create_research_container()
        with patch(__name__ + "._BUSY") as busy:
            busy.exists.return_value = True
            try:
                self._cleanup()
            except unittest.SkipTest:
                self.fail("site-busy skipped cleanup of the owned project")
