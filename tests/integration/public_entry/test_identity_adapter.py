"""Opt-in pinned OpenResty adapter checks without networks, Redis or a GPU."""

import json
import os
import subprocess
import unittest

import pytest

from search.operations.deployment.public_entry.profile import (
    APISIX_AUDIT_HTTP,
    APISIX_IMAGE,
)
from search.operations.shared.paths import repository_root
from tests.support.public_entry.networks import CLIENT_NETWORKS

pytestmark = [pytest.mark.web, pytest.mark.oss_policy_runtime]


ROOT = repository_root()


@unittest.skipUnless(
    os.environ.get("DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME") == "1",
    "explicit isolated Docker opt-in required",
)
class IdentityAdapterRuntimeTests(unittest.TestCase):
    def test_real_lua_identity_and_bounded_quota_response(self):
        audit_dicts = "\n".join(
            line
            for line in APISIX_AUDIT_HTTP.splitlines()
            if line.startswith("lua_shared_dict ")
        )
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--runtime",
                "runc",
                "--network",
                "none",
                "--cpus",
                "0.5",
                "--memory",
                "256m",
                "--memory-swap",
                "256m",
                "--pids-limit",
                "32",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,nodev,size=16m",
                "--env",
                "NVIDIA_VISIBLE_DEVICES=void",
                "--env",
                "DEPOSITAR_EDGE_KEY=" + "d" * 64,
                "--env",
                "DEPOSITAR_GUEST_SESSION_SECRET=" + "b" * 64,
                "--env",
                "DEPOSITAR_TEST_NETWORKS=" + json.dumps(CLIENT_NETWORKS),
                "--mount",
                f"type=bind,src={ROOT},dst=/source,readonly",
                "--entrypoint",
                "/usr/local/openresty/bin/resty",
                APISIX_IMAGE,
                "--http-conf",
                audit_dicts,
                "-I",
                "/usr/local/apisix",
                "-I",
                "/usr/local/apisix/deps/share/lua/5.1",
                "/source/tests/integration/public_entry/identity_adapter_contract.lua",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.assertIn("Lua contracts passed", result.stdout)
        # The adapter produced exactly the shared samples, each of which
        # tests.website_backend.test_website_identity feeds to the website's parser.
        produced = json.loads(
            next(
                line.removeprefix("client networks: ")
                for line in result.stdout.splitlines()
                if line.startswith("client networks: ")
            )
        )
        self.assertEqual(produced, dict(CLIENT_NETWORKS))
