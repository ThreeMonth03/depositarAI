"""Run the shipped abuse queries against local Alloy and Loki."""

import unittest
from contextlib import suppress
from socket import socket
from unittest.mock import patch

from tests.integration.public_entry.challenge_plan import render_plan

from . import abuse_fixture
from .abuse_fixture import ALLOY, LOKI, AbuseAlertFixture


@unittest.skipUnless(ALLOY and LOKI, "local Alloy and Loki binaries required")
class AbuseAlertTests(unittest.TestCase):
    def setUp(self):
        """Let another program take every port that the fixture chooses."""

        choose = abuse_fixture.loopback_port

        def taken_port():
            port = choose()
            other = self.enterContext(socket())
            # If this fails, the port is taken already.
            with suppress(OSError):
                other.bind(("127.0.0.1", port))
                other.listen()
            return port

        self.enterContext(
            patch(
                "tests.integration.observability.abuse_fixture.loopback_port",
                taken_port,
            )
        )

    def test_only_a_block_raises_the_alarm_with_raw_access_off(self):
        config = render_plan(observability_access=False)["assets"][
            "antibot-nginx.conf"
        ]
        self.assertNotIn("access_log /dev/stdout abuse_traffic", config)
        AbuseAlertFixture(self).check_repeated_query(
            {
                "event": "abuse_signal",
                "rule": "repeated_query",
                "request_id": "5" * 32,
                "subject": "a" * 32,
                "ttl_seconds": 0,
            }
        )

    def test_shared_saturation_alert_ignores_brief_bursts(self):
        # Rate and connection denials share this sampled edge log schema.
        AbuseAlertFixture(self).check_shared_saturation(
            {
                "event": "rate_limit",
                "route": "access",
                "source": "b" * 32,
                "status": 429,
                "duration_ms": 0,
                "sample_count": 33,
                "blocked": "0",
            }
        )
