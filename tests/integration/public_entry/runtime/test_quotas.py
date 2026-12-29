"""Check durable guest and network quotas across restarts."""

from __future__ import annotations

import pytest

from tests.integration.public_entry.runtime_fixture import (
    PublicEntryRuntimeFixture,
)

pytestmark = pytest.mark.docker(job="entry-policy-runtime")


class PublicEntryRuntimeTests(PublicEntryRuntimeFixture):
    counter_observer = True
    quota_per_guest = 2
    quota_per_network = 4

    def test_guest_quotas_restart_and_fail_closed(self):
        self.assertEqual(self.probe("access")["status"], 403)
        self.assertEqual(self.probe("spoof")["status"], 403)
        self.assertEqual(self.calls(), 0)

        for account in ("alice", "bob"):
            self.assertEqual(self.probe("verify", account)["status"], 200)
            guest = self.probe("access", account)
            self.assertEqual(guest["status"], 200)
            identity_cookies = [
                cookie
                for cookie in guest["cookies"]
                if cookie["name"].startswith("__Host-depositar-guest")
            ]
            self.assertTrue(identity_cookies)
            for cookie in identity_cookies:
                self.assertTrue(cookie["secure"])
                self.assertTrue(cookie["http_only"])
                self.assertFalse(cookie["domain_specified"])
                self.assertEqual(cookie["path"], "/")
                self.assertEqual(cookie["same_site"], "Lax")
            access = self.probe("access", account)["value"]
            self.assertEqual(access["mode"], "anonymous")
            self.assertEqual(access["principal"]["kind"], "guest")
            self.assertEqual(
                access["limits"],
                {"turns": 2, "window_seconds": self.quota_window_seconds},
            )
            self.assertEqual(self.probe("session", account)["status"], 200)
        # Even a stolen search token and correct internal headers cannot turn
        # an anonymous alternate/encoded route into an authenticated request.
        for path in (
            "/assets/../api/turn",
            "/assets/%2e%2e/api/turn",
            "/api/%74urn",
            "/api//turn",
        ):
            self.assertIn(
                self.probe("path", payload={"path": path})["status"],
                (400, 401, 403, 404, 405),
            )
        self.assertIn(
            self.probe(
                "path",
                payload={
                    "path": "/api/turn",
                    "method": "PUT",
                },
            )["status"],
            (400, 401, 403, 404, 405),
        )
        self.assertEqual(self.calls(), 0)
        for version in (0, 1):
            self.assertEqual(
                self.probe(
                    "turn",
                    "alice",
                    {
                        "query": "氣候",
                        "version": version,
                    },
                )["status"],
                200,
            )
        self.assertEqual(self.calls(), 2)
        self.assertEqual(
            self.probe(
                "turn",
                "alice",
                {
                    "query": "氣候",
                    "version": 2,
                },
            )["status"],
            429,
        )
        self.assertEqual(self.calls(), 2)
        self.assertEqual(
            self.probe(
                "turn",
                "bob",
                {
                    "query": "氣候",
                    "version": 0,
                },
            )["status"],
            200,
        )
        self.assertEqual(self.calls(), 3)
        self.spend_turns_on_source_networks([4, 4, 4])
        self.assertEqual(self.calls(), 15)

        self.compose("stop", "--timeout", "2", "quota-redis", timeout=15)
        self.assert_admission_unavailable(
            self.probe(
                "turn",
                "bob",
                {
                    "query": "氣候",
                    "version": 1,
                },
            )
        )
        self.assertEqual(self.calls(), 15)
        self.compose("start", "quota-redis", timeout=15)
        self.wait_for_redis()
        self.assertEqual(
            self.probe(
                "turn",
                "alice",
                {
                    "query": "氣候",
                    "version": 2,
                },
            )["status"],
            429,
        )
        self.assertEqual(
            self.probe(
                "turn",
                "bob",
                {
                    "query": "氣候",
                    "version": 1,
                },
            )["status"],
            200,
        )
        self.assertEqual(self.calls(), 16)
        # Bob used the last site-wide turn after Redis came back. Use a
        # different network so the network limit cannot mask a lost counter.
        self.assert_site_quota_denies_fresh_guest("source-4-after-redis")
        for _ in range(self.quota_per_guest):
            rejected = self.probe(
                "turn", "source-4-after-redis", {"query": "氣候", "version": 0}
            )
            self.assertEqual(rejected["status"], 429)
            self.assertEqual(
                rejected["value"]["error"]["code"], "global_quota_exceeded"
            )
        self.wait_for_turn_counts(
            individual=[0] + [2] * 7 + [4],
            network=[0] + [4] * 4,
            global_counts=[19],
        )

        self.compose("restart", "--timeout", "2", "quota-redis", timeout=15)
        self.wait_for_redis()
        self.assert_site_quota_denies_fresh_guest("source-5-after-full-redis")

        self.compose("restart", "public-entry", timeout=30)
        self.wait_ready()
        self.assertEqual(
            self.probe(
                "turn",
                "alice",
                {
                    "query": "氣候",
                    "version": 2,
                },
            )["status"],
            429,
        )
        self.assertEqual(self.calls(), 16)
        self.assert_site_quota_denies_fresh_guest("source-6-after-apisix")


class PublicEntryGuestAccessTests(PublicEntryRuntimeFixture):
    counter_observer = True

    def test_guest_identity_network_limits_and_durable_quotas(self):
        self.assertEqual(self.probe("verify", "visitor-one")["status"], 200)
        first = self.probe("access", "visitor-one")
        self.assertEqual(first["status"], 200)
        access = first["value"]
        self.assertEqual(access["mode"], "anonymous")
        self.assertEqual(access["principal"]["kind"], "guest")
        self.assertEqual(
            access["limits"],
            {"turns": 1, "window_seconds": self.quota_window_seconds},
        )
        self.assertEqual(self.probe("access", "visitor-one")["value"], access)
        flags = next(
            c
            for c in first["cookies"]
            if c["name"] == "__Host-depositar-guest"
        )
        self.assertTrue(flags["secure"] and flags["http_only"])
        self.assertFalse(flags["domain_specified"])
        self.assertEqual((flags["path"], flags["same_site"]), ("/", "Lax"))
        for account in ("visitor-two", "visitor-three"):
            self.assertEqual(self.probe("verify", account)["status"], 200)
        for account in ("visitor-one", "visitor-two", "visitor-three"):
            self.assertEqual(self.probe("session", account)["status"], 200)
        self.assertEqual(
            self.probe("turn", "visitor-one", {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        # A new search session retains the visitor's budget.
        self.assertEqual(self.probe("session", "visitor-one")["status"], 200)
        rejected = self.probe(
            "turn", "visitor-one", {"query": "氣候", "version": 0}
        )
        self.assertEqual(rejected["status"], 429)
        self.assertEqual(
            rejected["value"]["error"]["code"], "guest_quota_exceeded"
        )
        self.assertEqual(
            self.probe("turn", "visitor-two", {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        rejected = self.probe(
            "turn", "visitor-three", {"query": "氣候", "version": 0}
        )
        self.assertEqual(rejected["status"], 429)
        self.assertEqual(
            rejected["value"]["error"]["code"], "pool_quota_exceeded"
        )
        self.wait_for_turn_counts(
            individual=[0, 1, 2], network=[3], global_counts=[2]
        )
        self.assertEqual(self.calls(), 2)
        self.compose("restart", "public-entry", timeout=30)
        self.wait_ready()
        rejected = self.probe(
            "turn", "visitor-three", {"query": "氣候", "version": 0}
        )
        self.assertEqual(rejected["status"], 429)
        self.assertEqual(
            rejected["value"]["error"]["code"], "pool_quota_exceeded"
        )
        self.compose("stop", "--timeout", "2", "quota-redis", timeout=15)
        rejected = self.probe(
            "turn", "visitor-one", {"query": "氣候", "version": 0}
        )
        self.assert_admission_unavailable(rejected)
        self.assertEqual(self.calls(), 2)
