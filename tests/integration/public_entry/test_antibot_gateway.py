"""Real Anubis -> APISIX -> Redis -> BFF acceptance, without a GPU."""

import json
import subprocess
import time
import unittest
from ipaddress import ip_network

import pytest

from tests.integration.public_entry import test_runtime as runtime_fixture

pytestmark = pytest.mark.docker(job="entry-policy-common")


class AntibotGatewayFixture(runtime_fixture.PublicEntryRuntimeFixture):
    quota_per_network = 16
    session_diagnostics = True

    @classmethod
    def compose(cls, *arguments, timeout=30):
        try:
            return super().compose(*arguments, timeout=timeout)
        except (AssertionError, subprocess.TimeoutExpired) as error:
            if not arguments or arguments[0] != "up":
                raise
            raise AssertionError(cls._startup_diagnostic(error)) from None

    @classmethod
    def _startup_diagnostic(cls, error):
        # Only this disposable fixture's health state/logs are inspected.
        # Never include full inspect output, environment or mounted files.
        prefix = [
            "docker",
            "compose",
            "--project-name",
            cls.project,
            "--file",
            str(cls.compose_file),
        ]
        logs = cls.command(
            [
                *prefix,
                "logs",
                "--no-color",
                "--tail",
                "15",
                "antibot",
                "public-edge",
            ],
            timeout=10,
            check=False,
        ).stdout[-4000:]
        identifiers = cls.command(
            [
                *prefix,
                "ps",
                "--all",
                "--quiet",
                "antibot",
                "public-edge",
                "public-entry",
            ],
            timeout=10,
            check=False,
        ).stdout.split()
        health = cls._container_health(identifiers)
        diagnostic = str(error) + "\n" + logs + "\n" + json.dumps(health)
        for secret in (c * 64 for c in "abcdef"):
            diagnostic = diagnostic.replace(
                secret, "[fixture-secret-redacted]"
            )
        return diagnostic

    @classmethod
    def _container_health(cls, identifiers):
        if not identifiers:
            return []
        inspected = cls.command(
            ["docker", "inspect", *identifiers],
            timeout=10,
            check=False,
        )
        try:
            records = json.loads(inspected.stdout)
        except ValueError:
            return []
        return [_health_record(record) for record in records]


def _health_record(record):
    state = record.get("State", {})
    checks = state.get("Health", {})
    return {
        "name": record.get("Name"),
        "status": state.get("Status"),
        "exit_code": state.get("ExitCode"),
        "health": checks.get("Status"),
        "checks": [
            {
                "exit_code": check.get("ExitCode"),
                "output": check.get("Output", "")[-1000:],
            }
            for check in checks.get("Log", [])[-3:]
        ],
    }


class AntibotGatewayTests(AntibotGatewayFixture):
    pace_shared_nat = True

    def test_shared_nat_keeps_paced_visitors_working(self):
        accounts = [f"source-7-visitor-{index}" for index in range(9)]
        for _ in range(12):
            self.assertEqual(self.probe("session", accounts[0])["status"], 403)
        turn = {"query": "synthetic shared search", "version": 0}
        for visitor in accounts[:8]:
            self.open_guest_session(visitor)
            self.assertEqual(self.probe("turn", visitor, turn)["status"], 200)
        self.assertEqual(self.probe("access", accounts[0])["status"], 200)

        turn["version"] = 1
        for _ in range(12):
            rejected = self.probe("turn", accounts[0], turn)
            self.assertEqual(rejected["status"], 429)
            self.assertEqual(
                rejected["value"]["error"]["code"], "guest_quota_exceeded"
            )
        blocked = self.probe("turn", accounts[0], turn)
        self.assertEqual(blocked["status"], 429)
        error = blocked["value"]["error"]
        self.assertEqual(error["code"], "rate_limited")
        delay = error["retry_after_seconds"]
        self.assertGreater(delay, 550)
        self.assertLessEqual(delay, 600)
        self.assertEqual(blocked["retry_after"], [str(delay)])

        self.open_guest_session(accounts[8])
        turn["version"] = 0
        self.assertEqual(self.probe("turn", accounts[8], turn)["status"], 200)
        self.assertEqual(self.probe("access", accounts[1])["status"], 200)
        lines = self.compose(
            "logs", "--no-log-prefix", "--no-color", "public-edge"
        ).stdout.splitlines()
        records = [json.loads(line) for line in lines if line.startswith("{")]
        self.assertEqual(
            [
                row["rule"]
                for row in records
                if row["event"] == "abuse_block_started"
            ],
            ["quota"],
        )


class AntibotDurableQuotaTests(AntibotGatewayFixture):
    def test_guest_challenges_preserve_durable_quotas(self):
        self.compose("up", "--detach", "--wait", "antibot", timeout=45)
        self.assertEqual(self.probe("access", "guest")["status"], 403)
        denied = self.probe("session", "guest")
        self.assertEqual(denied["status"], 403)
        self.assertEqual(
            denied["value"]["error"],
            {"code": "challenge_required", "verification_path": "/verify"},
        )
        self.assertEqual(self.calls(), 0)

        self.assertEqual(self.probe("verify", "guest")["status"], 200)
        self.assertEqual(self.probe("session", "guest")["status"], 200)
        self.assertEqual(
            self.probe("turn", "guest", {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        self.assertEqual(self.calls(), 1)
        self.assertEqual(
            self.probe("turn", "guest", {"query": "氣候", "version": 1})[
                "status"
            ],
            429,
        )
        self.assertEqual(self.calls(), 1)

        self.assertEqual(self.probe("verify", "alice")["status"], 200)
        identity = self.probe("access", "alice")
        self.assertEqual(identity["status"], 200)
        self.assertEqual(identity["value"]["principal"]["kind"], "guest")
        self.assertEqual(self.probe("session", "alice")["status"], 200)
        self.assertEqual(
            self.probe("turn", "alice", {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        self.assertEqual(self.calls(), 2)

        # APISIX loads the generated real-IP rule for only the pinned edge.
        configured = self.compose(
            "exec",
            "--no-TTY",
            "public-entry",
            "cat",
            "/usr/local/apisix/conf/nginx.conf",
        ).stdout
        network = ip_network(
            self.entry_settings["network_subnets"]["antibot-gateway"]
        )
        self.assertIn(f"set_real_ip_from {network[-2]};", configured)

        # Missing challenge proof on encoded/alternate paths never reaches AI.
        for path in (
            "/assets/../api/turn",
            "/assets/%2e%2e/api/turn",
            "/api/%74urn",
            "/api//turn",
        ):
            blocked = self.probe("path", "unverified", {"path": path})
            self.assertIn(blocked["status"], (400, 401, 403, 404, 405))
        self.assertEqual(self.calls(), 2)

        for path in ("/api/.hidden", "/api/nested/%2ehidden"):
            with self.subTest(path=path):
                blocked = self.probe("path", "unverified", {"path": path})
                self.assertEqual(blocked["status"], 404)
                self.assertEqual(self.calls(), 2)

        self.assertEqual(self.probe("verify", "bob")["status"], 200)
        self.assertEqual(self.probe("session", "bob")["status"], 200)
        time.sleep(1)
        self.compose("stop", "--timeout", "2", "antibot", timeout=15)
        unavailable = self.probe(
            "turn", "bob", {"query": "氣候", "version": 0}
        )
        self.assert_admission_unavailable(unavailable)
        self.assertEqual(self.calls(), 2)
        self.compose("up", "--detach", "--wait", "antibot", timeout=45)

        self.compose("stop", "--timeout", "2", "quota-redis", timeout=15)
        quota_down = self.probe("turn", "bob", {"query": "氣候", "version": 0})
        self.assert_admission_unavailable(quota_down)
        self.assertEqual(self.calls(), 2)
        self.compose("start", "quota-redis", timeout=15)
        self.wait_for_redis()
        self.assertEqual(
            self.probe("turn", "bob", {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        self.assertEqual(self.calls(), 3)


class AntibotSessionManagementTests(
    runtime_fixture.PublicEntrySessionManagementTests
):
    challenge_lifetime = "10s"

    def test_session_management_keeps_identity_and_quota_boundaries(self):
        """Let the challenge expire. The guest gateway tests the rest."""
        self.expired_challenge_management(self.management_accounts())
        self.assertEqual(self.calls(), 0)


if __name__ == "__main__":
    unittest.main()
