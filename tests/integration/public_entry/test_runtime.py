"""Opt-in guest challenge, HTTPS cookie and durable admission tests.

Uses only disposable Compose resources and existing explicitly selected images.
No host port is published and every network is internal.
"""

from __future__ import annotations

import json
import time
import unittest
from collections import Counter
from typing import ClassVar

import pytest

from depositarai.operations.deployment.public_entry.policy import (
    QUOTA_DEFAULTS,
)

from . import session_checks
from .runtime_fixture import PublicEntryRuntimeFixture

pytestmark = pytest.mark.docker(job="entry-policy-runtime")


class PublicEntrySessionManagementTests(
    session_checks.PublicEntrySessionManagementTests
):
    """Check session management on the public entry."""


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


class PublicEntryConcurrencyTests(PublicEntryRuntimeFixture):
    counter_observer = True
    quota_per_guest = 2
    quota_per_network = 4
    burst_fixture = True

    def burst(self, action, accounts):
        payload = {"query": "氣候", "version": 0} if action == "turn" else {}
        results = self.probe(
            "burst",
            payload={
                "action": action,
                "requests": [
                    {"account": account, "payload": payload}
                    for account in accounts
                ],
            },
        )["results"]
        self.assertEqual(len(results), len(accounts))
        return results

    def turn_admissions(self, results):
        admitted = Counter()
        for result in results:
            status, code = result["status"], result["code"]
            # The fixture API is never busy here, and a proven busy reply
            # would be refunded rather than admitted.
            if status == 200 or (status, code) in {
                (429, "session_busy"),
                (409, "session_changed"),
            }:
                admitted[result["account"]] += 1
            else:
                self.assertEqual(status, 429, result)
                self.assertIn(
                    code,
                    {
                        "quota_exceeded",
                        "guest_quota_exceeded",
                        "pool_quota_exceeded",
                        "global_quota_exceeded",
                    },
                    result,
                )
        return admitted

    def assert_site_cap_across_source_networks(self):
        # Top up the four counted turns to fourteen using other networks.
        calls = self.calls()
        self.spend_turns_on_source_networks([4, 4, 2])
        self.assertEqual(self.calls(), calls + 10)

        # Each guest has unused allowance and each of these networks could
        # admit all four of its guests. Only the last two site slots bind.
        guests = [
            f"source-{network}-visitor-{number}"
            for network in range(5, 8)
            for number in range(4)
        ]
        for guest in guests:
            self.open_guest_session(guest)
        calls = self.calls()
        results = self.burst("turn", guests)
        admitted = self.turn_admissions(results)
        self.assertEqual(sum(admitted.values()), 2, results)
        self.assertTrue(all(count == 1 for count in admitted.values()))
        site_rejections = [
            result
            for result in results
            if result["code"] == "global_quota_exceeded"
        ]
        self.assertEqual(
            [result["status"] for result in site_rejections],
            [429] * 10,
            results,
        )
        self.assertEqual(self.calls(), calls + 2)
        self.assert_site_quota_denies_fresh_guest("source-4-after-burst")

    def test_guest_bursts_keep_individual_network_and_session_caps(self):
        guests = ("alice", "bob", "carol", "dave")
        for account in guests:
            self.assertEqual(self.probe("verify", account)["status"], 200)
            self.assertEqual(self.probe("session", account)["status"], 200)
        self.assertEqual(self.calls(), 0)

        # Input validation happens after gateway admission. This malformed
        # query consumes one of Alice's two entries without starting inference.
        malformed = self.probe(
            "turn", "alice", {"query": {"bad": "input"}, "version": 0}
        )
        self.assertEqual(malformed["status"], 422)
        self.assertEqual(
            malformed["value"], {"error": {"code": "invalid_request"}}
        )
        self.assertEqual(self.calls(), 0)
        admissions = Counter({"alice": 1})

        first = self.burst("turn", ["alice"] * 4)
        alice = self.turn_admissions(first)
        self.assertEqual(alice, Counter({"alice": 1}))
        admissions.update(alice)
        self.assertEqual(self.calls(), 1)

        # Refill the shared edge bucket, then race twelve requests for the
        # two remaining source-network admissions.
        time.sleep(2)
        results = self.burst("turn", ["bob", "carol", "dave"] * 4)
        others = self.turn_admissions(results)
        self.assertEqual(sum(others.values()), 2)
        admissions.update(others)
        self.assertEqual(sum(admissions.values()), 4)
        self.assertTrue(all(count <= 2 for count in admissions.values()))
        calls = self.calls()
        self.assertGreaterEqual(calls, 2)
        self.assertLessEqual(calls, 3)
        # Version failures count as admitted HTTP requests. Comparing only
        # successful model calls would let a failed reply hide overshoot.
        personal = Counter(
            r["account"]
            for r in first + results
            if r["code"] == "guest_quota_exceeded"
        )
        spent = admissions + personal
        self.wait_for_turn_counts(
            individual=sorted(spent[guest] for guest in guests),
            network=[1 + len(first) + len(results) - personal.total()],
            global_counts=[admissions.total()],
        )
        for account in guests:
            rejected = self.probe(
                "turn", account, {"query": "氣候", "version": 0}
            )
            self.assertEqual(rejected["status"], 429)
            expected = (
                "guest_quota_exceeded"
                if spent[account] >= self.quota_per_guest
                else "pool_quota_exceeded"
            )
            self.assertEqual(rejected["value"]["error"]["code"], expected)
        self.assertEqual(self.calls(), calls)

        # A new session ends Alice's oldest idle one, so only the counter of
        # new sessions stops her. It includes the session from above.
        sessions = Counter(
            (result["status"], result["code"])
            for result in self.burst("session", ["alice"] * 12)
        )
        refused = sessions.pop((429, "quota_exceeded"))
        self.assertEqual(refused, 13 - QUOTA_DEFAULTS["session_per_guest"])
        self.assertEqual([200], [status for status, _ in sessions], sessions)
        # One visitor cannot monopolize another guest's session allowance.
        time.sleep(1)
        self.assertEqual(self.probe("session", "bob")["status"], 200)
        self.assertEqual(self.calls(), calls)
        self.assert_site_cap_across_source_networks()


class PublicEntryTracePolicyTests(PublicEntryRuntimeFixture):
    web_environment: ClassVar[dict[str, str]] = {
        "WEB_SHARED_SEARCHES_ROOT": "/tmp/public-trace-fixture"
    }

    def test_public_gateway_without_persistent_capture_keeps_search(self):
        account = "trace-guest"
        self.assertEqual(self.probe("verify", account)["status"], 200)
        access = self.probe("access", account)
        self.assertEqual(access["status"], 200, access)
        policy = access["value"]["trace_policy"]
        self.assertFalse(policy["available"])
        self.assertEqual(
            "deletion_contact_missing", policy["unavailable_reason"]
        )
        opened = self.probe(
            "session",
            account,
            {"capture": True, "consent_version": policy["consent_version"]},
        )
        self.assertEqual(opened["status"], 200, opened)
        trace = opened["value"]["trace"]
        self.assertFalse(trace["enabled"])
        self.assertIsNone(trace["shared_search_id"])
        self.assertEqual("unavailable", trace["capture_status"])
        response = self.probe(
            "turn", account, {"query": "尋找海岸潮位觀測", "version": 0}
        )
        self.assertEqual(response["status"], 200, response)
        self.assertEqual(response["value"]["version"], 1)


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


class PublicEntryNetworkConcurrencyTests(PublicEntryRuntimeFixture):
    counter_observer = True
    burst = PublicEntryConcurrencyTests.burst
    turn_admissions = PublicEntryConcurrencyTests.turn_admissions
    burst_fixture = True
    quota_per_guest = 1
    quota_per_network = 2

    def test_parallel_guests_share_a_source_network_budget(self):
        guests = ["visitor-" + str(i) for i in range(4)]
        for visitor in guests:
            self.assertEqual(self.probe("verify", visitor)["status"], 200)
            self.assertEqual(self.probe("session", visitor)["status"], 200)
        time.sleep(2)
        results = self.burst("turn", guests)
        admitted = self.turn_admissions(results)
        self.assertEqual(sum(admitted.values()), 2)
        self.assertTrue(all(count <= 1 for count in admitted.values()))
        self.assertEqual(
            sum(result["code"] == "pool_quota_exceeded" for result in results),
            2,
        )
        self.assertEqual(self.calls(), 2)
        self.wait_for_turn_counts(
            individual=[0, 0, 1, 1], network=[4], global_counts=[2]
        )
        self.race_for_last_network_place()

    def race_for_last_network_place(self):
        guests = ["source-1-first", "source-1-second"]
        for account in guests:
            self.open_guest_session(account)
        self.spend_turns_on_source_networks([1])
        before = self.calls()
        results = self.burst("turn", guests)
        self.assertCountEqual(
            [(r["status"], r["code"]) for r in results],
            [(200, None), (429, "pool_quota_exceeded")],
        )
        self.assertEqual(self.calls(), before + 1)
        self.wait_for_turn_counts(
            individual=[0, 0, 0, 1, 1, 1, 1],
            network=[3, 4],
            global_counts=[4],
        )


class PublicEntrySpeedTests(PublicEntryRuntimeFixture):
    counter_observer = True
    burst = PublicEntryConcurrencyTests.burst
    burst_fixture = True
    quota_per_guest = 3
    quota_per_network = 4

    @classmethod
    def configure_storage_fixture(cls, root):
        super().configure_storage_fixture(root)
        path = root / "public-entry/apisix.yaml"
        routes = json.loads(path.read_text().removesuffix("#END\n"))
        (turn,) = [r for r in routes["routes"] if r["id"] == "turn"]
        turn["plugins"]["limit-req"].update(rate=1, burst=0)
        path.write_text(json.dumps(routes) + "\n#END\n")

    def test_speed_refusal_leaves_all_quotas_free(self):
        guests = ["slow", "fast"]
        for guest in guests:
            self.open_guest_session(guest)
        results = self.burst("turn", guests)
        self.assertCountEqual(
            [(r["status"], r["code"]) for r in results],
            [(200, None), (429, "rate_limited")],
        )
        self.assertEqual(self.calls(), 1)
        self.wait_for_turn_counts(
            individual=[1], network=[1], global_counts=[1]
        )


if __name__ == "__main__":
    unittest.main()
