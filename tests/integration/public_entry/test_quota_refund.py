"""Opt-in quota refund checks with the pinned OpenResty and Redis images.

Each check runs one disposable container without a network, GPU or service
state. The full gateway path is covered by the public-entry runtime tests.
"""

import hashlib
import hmac
import json
import re
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace

import pytest

from depositarai.operations.deployment.public_entry import redis_disk
from depositarai.operations.deployment.public_entry.quota import render_refund
from depositarai.operations.image_recipes import APISIX_IMAGE, REDIS_BASE
from depositarai.operations.shared.paths import repository_root

pytestmark = pytest.mark.docker(job="entry-policy-runtime")


ROOT = repository_root()
PLUGIN = (
    ROOT
    / "src/depositarai/operations/deployment/public_entry/quota_refund.lua"
)
EDGE_KEY = "d" * 64
NONCE = "0123456789abcdef" * 2
SANDBOX = [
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
]
# The release script, exactly as the plugin sends it to Redis.
RELEASE = re.compile(r"\nlocal RELEASE = \[\[\n(.*?)\]\]\n", re.S)


def run(arguments):
    return subprocess.run(
        [*SANDBOX, *arguments],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


class QuotaRefundRuntimeTests(unittest.TestCase):
    def test_pinned_limiter_priorities(self):
        for plugin, priority in (
            ("limit-count/init", 1002),
            ("limit-req", 1001),
        ):
            with self.subTest(plugin=plugin):
                result = run(
                    [
                        "--entrypoint",
                        "/bin/cat",
                        APISIX_IMAGE,
                        f"/usr/local/apisix/apisix/plugins/{plugin}.lua",
                    ]
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertRegex(
                    result.stdout, rf"(?m)^\s*priority\s*=\s*{priority}\b"
                )

    def test_real_lua_releases_shared_refusals_and_proven_busy_turns(self):
        config = SimpleNamespace(
            quota_per_network=60,
            quota_global=300,
            quota_window_seconds=3600,
            quota_global_window_seconds=600,
            session_per_guest=10,
            session_per_network=40,
            session_global=1000,
        )
        # The website's proof; its own tests use the same construction.
        proof = hmac.new(
            EDGE_KEY.encode(),
            b"depositar-quota-refund:" + NONCE.encode(),
            hashlib.sha256,
        ).hexdigest()
        result = run(
            [
                "--env",
                "DEPOSITAR_EDGE_KEY=" + EDGE_KEY,
                "--env",
                "DEPOSITAR_REDIS_PASSWORD=" + "f" * 64,
                "--env",
                "DEPOSITAR_TEST_REFUND_CONF="
                + json.dumps(render_refund(config)),
                "--env",
                "DEPOSITAR_TEST_SESSION_REFUND_CONF="
                + json.dumps(render_refund(config, session=True)),
                "--env",
                "DEPOSITAR_TEST_REFUND_NONCE=" + NONCE,
                "--env",
                "DEPOSITAR_TEST_REFUND_PROOF=" + proof,
                # APISIX's variable resolver loads its native YAML module.
                "--env",
                "LUA_CPATH=/usr/local/apisix/deps/lib/lua/5.1/?.so;;",
                "--mount",
                f"type=bind,src={ROOT},dst=/source,readonly",
                "--entrypoint",
                "/usr/local/openresty/bin/resty",
                APISIX_IMAGE,
                "-I",
                "/usr/local/apisix",
                "-I",
                "/usr/local/apisix/deps/share/lua/5.1",
                "/source/tests/integration/public_entry/"
                "quota_refund_contract.lua",
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.assertIn("quota refund Lua contract passed", result.stdout)

    def test_real_redis_release_never_creates_or_underflows_counters(self):
        (script,) = RELEASE.findall(PLUGIN.read_text(encoding="utf-8"))
        (rules,) = re.findall(
            r"user gateway on #[^\\\n]*?(-@all [^\\\n]+)\\n", redis_disk.START
        )
        prefix = "plugin-limit-count:v1:/routes/turn:1:"
        # Run as the gateway's own restricted Redis user.
        shell = (Path(__file__).parent / "fixtures/quota_refund.sh").read_text(
            encoding="utf-8"
        )
        result = run(
            [
                "--entrypoint",
                "/bin/sh",
                REDIS_BASE,
                "-c",
                shell,
                "refund-script",
                script,
                prefix,
                # A source network's key carries the HMAC the adapter names
                # it by.
                "network:" + "c" * 64 + ":" + "b" * 64 + ":20000",
                *rules.split(),
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        released, live, network, empty, forever, created, ttl = (
            result.stdout.split()
        )
        # Only the live counters are released; an empty, untimed, expired or
        # missing key stays as it was.
        self.assertEqual(
            (released, live, network, empty, forever, created),
            ("2", "2", "1", "0", "5", "0"),
        )
        self.assertTrue(90 <= int(ttl) <= 100, ttl)


if __name__ == "__main__":
    unittest.main()
