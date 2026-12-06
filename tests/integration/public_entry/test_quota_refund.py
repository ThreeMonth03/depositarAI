"""Opt-in busy-refund checks with the pinned OpenResty and Redis images.

Each check runs one disposable container without a network, GPU or service
state. The full gateway path is covered by the public-entry runtime tests.
"""

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace
import unittest

from search.operations.deployment.public_entry.profile import (
    APISIX_IMAGE,
    REDIS_IMAGE,
    REDIS_START,
)
from search.operations.deployment.public_entry.quota import render_refund


ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "search/operations/deployment/public_entry/quota_refund.lua"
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


@unittest.skipUnless(
    os.environ.get("DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME") == "1",
    "explicit isolated Docker opt-in required",
)
class QuotaRefundRuntimeTests(unittest.TestCase):
    def test_real_lua_releases_only_proven_busy_reservations(self):
        config = SimpleNamespace(
            access_mode="mixed", quota_global=100, session_limit=10
        )
        anonymous = SimpleNamespace(
            access_mode="anonymous",
            quota_per_network=60,
            quota_global=300,
            quota_window_seconds=3600,
            quota_global_window_seconds=600,
            session_limit=10,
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
                "DEPOSITAR_TEST_ANONYMOUS_REFUND_CONF="
                + json.dumps(render_refund(anonymous)),
                "--env",
                "DEPOSITAR_TEST_SESSION_REFUND_CONF="
                + json.dumps(render_refund(anonymous, session=True)),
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
        (rules,) = re.findall(r"(-@all [^\\]+)\\n", REDIS_START)
        prefix = "plugin-limit-count:v1:/routes/turn:1:"
        # Run as the gateway's own restricted Redis user.
        shell = """set -eu
redis-server --port 0 --unixsocket /tmp/redis.sock --unixsocketperm 700 \
 --save '' --appendonly no --dir /tmp --pidfile /tmp/redis.pid \
 --logfile /tmp/redis.log --daemonize yes
for attempt in $(seq 50); do
 redis-cli -s /tmp/redis.sock ping >/dev/null 2>&1 && break
 sleep 0.1
done
admin() { redis-cli -s /tmp/redis.sock "$@"; }
admin ACL SETUSER gateway on '>fixture' "~$2*" $3 >/dev/null
admin SET "$2live" 3 EX 100 >/dev/null
admin SET "$2$4" 2 EX 100 >/dev/null
admin SET "$2empty" 0 EX 100 >/dev/null
admin SET "$2forever" 5 >/dev/null
admin SET "$2gone" 1 PX 1 >/dev/null
sleep 0.05
redis-cli -s /tmp/redis.sock --user gateway --pass fixture \
 --no-auth-warning EVAL "$1" 6 \
 "$2live" "$2$4" "$2empty" "$2forever" "$2gone" "$2missing"
admin GET "$2live"
admin GET "$2$4"
admin GET "$2empty"
admin GET "$2forever"
admin EXISTS "$2gone" "$2missing"
admin TTL "$2live"
"""
        result = run(
            [
                "--entrypoint",
                "/bin/sh",
                REDIS_IMAGE,
                "-c",
                shell,
                "refund-script",
                script,
                prefix,
                rules,
                # A source network's key carries the HMAC the adapter names
                # it by.
                "network:" + "c" * 64 + ":" + "b" * 64 + ":20000",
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
