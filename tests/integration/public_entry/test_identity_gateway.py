"""Real cookie tampering and owner transitions never reuse an earlier
session.
"""

import json
import unittest
from pathlib import Path

import pytest

from tests.integration.public_entry import test_runtime as runtime_fixture

pytestmark = [
    pytest.mark.web,
    pytest.mark.oss_gateway_b,
    pytest.mark.docker(job="private-website-oss-gateway-b"),
]


# Only synthetic credentials in the disposable probe container are accessed.
# Nothing returns raw cookie or bearer values to the host test process.
COOKIE_PROBE = (Path(__file__).parent / "fixtures/cookie_probe.py").read_text(
    encoding="utf-8"
)


class IdentityGatewayTests(runtime_fixture.PublicEntryRuntimeFixture):
    @classmethod
    def wait_ready(cls):
        try:
            return super().wait_ready()
        except AssertionError as error:
            logs = cls.compose(
                "logs",
                "--tail",
                "15",
                "public-entry",
                "public-web",
                "public-frontend",
                "tls-front",
            ).stdout[-4000:]
            for value in (letter * 64 for letter in "abcdef"):
                logs = logs.replace(value, "[fixture credential]")
            raise AssertionError(str(error) + "\n" + logs) from None

    def cookie(self, account, operation, argument="unused"):
        result = self.compose(
            "exec",
            "--no-TTY",
            "probe",
            "python",
            "-c",
            COOKIE_PROBE,
            account,
            operation,
            argument,
        )
        return json.loads(result.stdout)

    def test_tampered_guest_cookie_and_fresh_challenge_keep_session_ownership(
        self,
    ):
        account = "identity-transition"
        self.assertEqual(self.probe("verify", account)["status"], 200)
        original = self.probe("access", account)["value"]["principal"]
        self.assertEqual(original["kind"], "guest")
        self.assertEqual(self.probe("session", account)["status"], 200)
        self.cookie(account, "snapshot", "guest")
        self.cookie(account, "tamper", "__Host-depositar-guest")
        # A new challenge is needed to become another guest; the old
        # valid pass would recreate the original subject by design.
        self.assertEqual(
            self.probe("verify", account, {"renew": True})["status"], 200
        )
        replacement = self.probe("access", account)["value"]["principal"]
        self.assertEqual(replacement["kind"], "guest")
        self.assertNotEqual(replacement["id"], original["id"])
        denied = self.probe("turn", account, {"query": "氣候", "version": 0})
        self.assertEqual(denied["status"], 410, denied)
        self.assertEqual(self.cookie(account, "delete")["status"], 200)
        self.assertEqual(self.calls(), 0)

        # Wrong-owner cleanup did not remove the original guest's session.
        self.cookie(account, "restore", "guest")
        self.assertEqual(
            self.probe("turn", account, {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        self.assertEqual(self.calls(), 1)


class GuestSessionManagementTests(
    runtime_fixture.PublicEntrySessionManagementTests
):
    """Exercise guest session management on the HTTPS fixture."""


if __name__ == "__main__":
    unittest.main()
