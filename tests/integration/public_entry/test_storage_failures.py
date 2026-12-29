"""Exercise failed writes on the real public admission services."""

import os
import shutil
import time
import unittest
from pathlib import Path

import pytest

from tests.integration.public_entry import runtime_fixture
from tests.integration.public_entry.entry_fixture import with_redis_acl_user

pytestmark = pytest.mark.docker(job="entry-policy-common")


FIXTURES = Path(__file__).with_name("fixtures")


class PublicEntryStorageFailureTests(
    runtime_fixture.PublicEntryRuntimeFixture
):
    web_app = "tests.support.public_entry.fixture:observed_web_app"

    @classmethod
    def configure_storage_fixture(cls, root):
        for name in ("limit_writes.py", "open_checks.py"):
            shutil.copyfile(FIXTURES / name, root / name)
        path = root / "public-entry/redis-start.sh"
        path.write_text(
            with_redis_acl_user(
                path.read_text(),
                "user fixture-storage on #%s "
                "~fixture-storage -@all +config|set +set +get +dbsize",
            )
        )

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

    def container(self, service):
        container = self.compose("ps", "--quiet", service).stdout.strip()
        self.assertRegex(container, r"^[0-9a-f]{64}$")
        return container

    def run_beside(self, service, space, program, *arguments, timeout=30):
        """Run a fixture program in the "network" or "pid" of a service."""
        spaces = {
            "network": "none",
            space: "container:" + self.container(service),
        }
        image = self.image(
            "DEPOSITAR_TEST_PUBLIC_FIXTURE_IMAGE",
            "depositar-search-api-tests:ci",
        )
        self.command(
            [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                *(f"--{name}={value}" for name, value in spaces.items()),
                "--user",
                f"{os.geteuid()}:{os.getegid()}",
                "--env",
                "NVIDIA_VISIBLE_DEVICES=void",
                "--read-only",
                "--mount",
                f"type=bind,src={self.fixture_root / program},"
                f"dst=/fixture/{program},readonly",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--entrypoint",
                "python",
                image,
                f"/fixture/{program}",
                *arguments,
            ],
            timeout=timeout,
        )

    def limit_writes(self, service, process, byte_limit):
        self.run_beside(
            service, "pid", "limit_writes.py", process, str(byte_limit)
        )

    def restart_antibot(self):
        self.compose("restart", "antibot", timeout=45)
        self.wait_ready()

    def started_at(self, service):
        name = self.container(service)
        output = ("--format", "{{.State.StartedAt}}")
        return self.command(["docker", "inspect", *output, name]).stdout

    def assert_turn_runs(self, account):
        result = self.probe("turn", account, {"query": "氣候", "version": 0})
        self.assertEqual(result["status"], 200, result)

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
            "from tests.support.public_entry.fixture import "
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

    def test_anubis_challenges_do_not_depend_on_file_writes(self):
        account = "anubis-storage"
        prepared = self.probe("verify", account, {"prepare_only": True})
        self.assertEqual(prepared["status"], 403)

        self.limit_writes("antibot", "anubis", 1)
        self.addCleanup(self.restart_antibot)
        redeemed = self.probe("verify", account, {"redeem_only": True})
        self.assertEqual(redeemed["status"], 200)
        self.assertEqual(self.probe("session", account)["status"], 200)
        database = self.fixture_root / "public-entry/antibot-data/anubis.bdb"
        self.assertFalse(database.exists())

    def test_browser_checks_take_nothing_from_the_counters(self):
        for account in ("source-1-first", "source-1-second"):
            self.open_guest_session(account)
        oldest = "source-1-oldest"
        self.probe("verify", oldest, {"prepare_only": True})
        started = self.started_at("antibot")
        counters = self.redis("DBSIZE", succeeds=False)
        # Anubis keeps 10,000 checks, so these replace all the others.
        # Anubis uses the network of the edge.
        self.run_beside(
            "public-edge", "network", "open_checks.py", "10000", timeout=180
        )
        redeemed = self.probe("verify", oldest, {"redeem_only": True})
        self.assertEqual(redeemed["status"], 503)
        self.assertEqual(self.started_at("antibot"), started)
        self.assertEqual(self.redis("DBSIZE", succeeds=False), counters)
        self.assert_turn_runs("source-1-first")
        # A new check still works, and a pass outlives a restart.
        self.assertEqual(self.probe("verify", oldest)["status"], 200)
        self.restart_antibot()
        self.assert_turn_runs("source-1-second")


if __name__ == "__main__":
    unittest.main()
