"""Exercise failed writes on the real public admission services."""

import json
import os
import time
import unittest

from tests.integration.public_entry import test_runtime


LIMIT_WRITES = r"""
import os
from pathlib import Path
import resource
import sys

process, limit = sys.argv[1:]
pids = []
for path in Path("/proc").iterdir():
    if not path.name.isdecimal():
        continue
    try:
        if (path / "comm").read_text().strip() != process:
            continue
        args = (path / "cmdline").read_bytes().split(b"\0")
        if b"-healthcheck" not in args and path.stat().st_uid == os.getuid():
            pids.append(int(path.name))
    except FileNotFoundError:
        continue
(pid,) = pids
_, hard = resource.prlimit(pid, resource.RLIMIT_FSIZE)
resource.prlimit(pid, resource.RLIMIT_FSIZE, (int(limit), hard))
"""


class PublicEntryStorageFailureTests(test_runtime.PublicEntryRuntimeFixture):
    web_app = "search.tests.public_entry.fixture:observed_web_app"

    @classmethod
    def configure_storage_fixture(cls, root):
        path = root / "public-entry/redis-start.sh"
        source = path.read_text()
        marker = "unset password digest\n"
        if source.count(marker) != 1:
            raise AssertionError("fixture Redis ACL initialization changed")
        writer = (
            "printf 'user fixture-storage on #%s "
            "~fixture-storage -@all +config|set +set +get\\n' "
            '"$digest" >> /tmp/users.acl\n'
        )
        path.write_text(source.replace(marker, writer + marker))

    def redis(self, *args, succeeds=True):
        response = self.compose(
            "exec",
            "--no-TTY",
            "quota-redis",
            "/bin/sh",
            "-c",
            'export REDISCLI_AUTH="$(cat /run/secrets/redis-password)"; '
            'exec redis-cli --no-auth-warning --user fixture-storage "$@"',
            "fixture-storage",
            *args,
        ).stdout.strip()
        if succeeds:
            self.assertEqual(response, "OK")
        return response

    def limit_writes(self, service, process, byte_limit):
        container = self.compose("ps", "--quiet", service).stdout.strip()
        self.assertRegex(container, r"^[0-9a-f]{64}$")
        image = self.image(
            "DEPOSITAR_TEST_PUBLIC_FIXTURE_IMAGE", "depositar-search-api:ci"
        )
        self.command(
            [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--network",
                "none",
                "--pid",
                "container:" + container,
                "--user",
                f"{os.geteuid()}:{os.getegid()}",
                "--env",
                "NVIDIA_VISIBLE_DEVICES=void",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--entrypoint",
                "python",
                image,
                "-c",
                LIMIT_WRITES,
                process,
                str(byte_limit),
            ]
        )

    def assert_turn_blocked(self, account, baseline):
        result = self.probe("turn", account, {"query": "氣候", "version": 0})
        self.assert_admission_unavailable(result)
        self.assertEqual(self.forwarding(), baseline)

    def forwarding(self):
        count = self.compose(
            "exec",
            "--no-TTY",
            "public-web",
            "python",
            "-c",
            "from search.tests.public_entry.fixture import "
            "STORAGE_FORWARD_COUNT as counter; "
            "print(counter.stat().st_size if counter.exists() else 0)",
        ).stdout
        return int(count), self.calls()

    def test_redis_maxmemory_refusal_never_reaches_the_backend(self):
        account = "redis-memory"
        self.open_guest_session(account)
        baseline = self.forwarding()
        self.assertGreater(baseline[0], 0)
        self.redis("CONFIG", "SET", "maxmemory", "1")
        self.addCleanup(self.redis, "CONFIG", "SET", "maxmemory", "64mb")

        refused = self.redis("SET", "fixture-storage", "test", succeeds=False)
        self.assertTrue(refused.startswith("OOM "))
        self.assert_turn_blocked(account, baseline)

    def test_redis_aof_append_failure_never_reaches_the_backend(self):
        account = "redis-aof"
        self.open_guest_session(account)
        baseline = self.forwarding()
        self.assertGreater(baseline[0], 0)
        aof = self.fixture_root / "public-entry/redis-data/appendonlydir"
        (tail,) = aof.glob("*.incr.aof")
        length = tail.stat().st_size
        self.assertGreater(length, 0)

        self.limit_writes("quota-redis", "redis-server", length)
        self.addCleanup(
            self.compose,
            "up",
            "--detach",
            "--wait",
            "--no-recreate",
            "quota-redis",
            timeout=45,
        )
        self.assert_turn_blocked(account, baseline)
        log = self.compose("logs", "--no-color", "quota-redis").stdout
        self.assertTrue("Error writing to the AOF file: File too large" in log)
        self.assertEqual(tail.stat().st_size, length)

    def test_redis_automatically_rewrites_quota_aof(self):
        aof = self.fixture_root / "public-entry/redis-data/appendonlydir"
        previous_bases = set(aof.glob("*.base.rdb"))
        # Reach the real rewrite trigger with a small disposable journal.
        self.redis("CONFIG", "SET", "auto-aof-rewrite-min-size", "65536")
        self.addCleanup(
            self.redis, "CONFIG", "SET", "auto-aof-rewrite-min-size", "64mb"
        )
        for index in range(12):
            self.redis("SET", "fixture-storage", f"{index:02d}" + "q" * 8192)

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if set(aof.glob("*.base.rdb")) - previous_bases:
                break
            time.sleep(0.1)
        else:
            self.fail("quota AOF did not rewrite automatically")
        self.assertEqual(
            self.redis("GET", "fixture-storage", succeeds=False),
            "11" + "q" * 8192,
        )

    def test_anubis_storage_failure_keeps_challenge_proof_unusable(self):
        account = "anubis-storage"
        self.open_guest_session("anubis-control")
        prepared = self.probe("verify", account, {"prepare_only": True})
        self.assertEqual(prepared["status"], 403)
        baseline = self.forwarding()
        self.assertGreater(baseline[0], 0)

        self.limit_writes("antibot", "anubis", 1)
        self.addCleanup(self.compose, "restart", "antibot", timeout=45)
        failed = self.probe("verify", account, {"redeem_only": True})
        self.assertEqual(failed["status"], 503)
        self.assertEqual(failed["retry_after"], ["2"])
        self.assert_proof_storage_error(failed["request_id"])
        denied = self.probe("session", account)
        self.assertEqual(denied["status"], 403)
        self.assertEqual(self.forwarding(), baseline)

    def assert_proof_storage_error(self, request_id):
        self.assertRegex(request_id, r"^[0-9a-f]{32}$")
        identifier = self.compose(
            "ps", "--quiet", "public-edge"
        ).stdout.strip()
        logs = self.command(["docker", "logs", identifier])
        records = [json.loads(line) for line in logs.stdout.splitlines()]
        proof = [row for row in records if row["request_id"] == request_id]
        self.assertEqual(len(proof), 1)
        self.assertEqual(proof[0]["event"], "challenge_error")
        self.assertEqual(proof[0]["status"], 503)


if __name__ == "__main__":
    unittest.main()
