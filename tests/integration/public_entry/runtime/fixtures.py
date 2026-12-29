"""Send concurrent guest requests through the entry."""

from __future__ import annotations

from collections import Counter

from tests.integration.public_entry.runtime_fixture import (
    PublicEntryRuntimeFixture,
)


class BurstFixture(PublicEntryRuntimeFixture):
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
