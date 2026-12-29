"""Race guest and network admissions against shared limits."""

from __future__ import annotations

import time
from collections import Counter

import pytest

from depositarai.operations.deployment.public_entry.policy import (
    QUOTA_DEFAULTS,
)

from .fixtures import BurstFixture

pytestmark = pytest.mark.docker(job="entry-policy-runtime")


class PublicEntryConcurrencyTests(BurstFixture):
    counter_observer = True
    quota_per_guest = 2
    quota_per_network = 4
    burst_fixture = True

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


class PublicEntryNetworkConcurrencyTests(BurstFixture):
    counter_observer = True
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
