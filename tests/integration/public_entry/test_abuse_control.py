"""Exercise the rendered edge policy against disposable traffic fixtures."""

import hashlib
import os
import shutil
import subprocess
import unittest
from pathlib import Path

import pytest

from tests.integration.public_entry.test_challenge_edge import render_plan

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]


class AbuseControlTests(unittest.TestCase):
    def test_render_binds_policy_and_keeps_private_access_opt_in(self):
        plan = render_plan(public_origin="https://depositarai.test")
        assets = plan["assets"]
        config = assets["antibot-nginx.conf"]
        source = assets["abuse.js"]
        self.assertIn(hashlib.sha256(source.encode()).hexdigest(), config)
        self.assertIn("if ($abuse_retry != 0) { return 418; }", config)
        self.assertIn("proxy_hide_header X-Depositar-Turn-Signal;", config)
        self.assertNotIn("access_log /dev/stdout abuse_traffic", config)
        self.assertIn(
            "access_log /dev/stdout abuse_traffic",
            render_plan(observability_access=True)["assets"][
                "antibot-nginx.conf"
            ],
        )
        functions = [
            f
            for route in plan["apisix_routes"]["routes"]
            for f in route["plugins"]["serverless-pre-function"]["functions"]
            if "X-Depositar-Observe-Turn" in f
        ]
        self.assertEqual(len(functions), 1)

    @unittest.skipUnless(shutil.which("node"), "Node.js is not on PATH")
    def test_synthetic_traffic_and_paced_twenty_minutes(self):
        source = render_plan(public_origin="https://depositarai.test")[
            "assets"
        ]["abuse.js"]
        process = subprocess.run(
            [
                "node",
                "--test",
                str(Path(__file__).with_name("abuse_control.test.cjs")),
            ],
            env={**os.environ, "DEPOSITAR_TEST_POLICY": source},
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(
            process.returncode, 0, process.stdout + process.stderr
        )
