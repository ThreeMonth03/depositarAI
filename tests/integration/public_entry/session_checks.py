"""Share session management checks across the guest gateways."""

from __future__ import annotations

import time

from .runtime_fixture import PublicEntryRuntimeFixture


class PublicEntrySessionManagementTests(PublicEntryRuntimeFixture):
    counter_observer = True
    quota_per_network = 8

    def management(self, action, account, options=None):
        # Keep these checks inside the unchanged gateway's ordinary IP rate.
        time.sleep(0.35)
        return self.probe(action, account, options)

    def assert_disabled_management(self, account):
        status = self.management("session-status", account)
        withdrawn = self.management("session-withdraw", account)
        for response in (status, withdrawn):
            self.assertEqual(response["status"], 200, response)
            # After a search, the page also learns how to go on from a reload.
            self.assertEqual(set(response["value"]) - {"resume"}, {"trace"})
            trace = response["value"]["trace"]
            self.assertFalse(trace["enabled"])
            self.assertIsNone(trace["shared_search_id"])
            self.assertEqual(trace["capture_status"], "disabled")
            self.assertEqual(trace["deletion_status"], "none")
        self.assertNotIn("resume", withdrawn["value"])
        self.assertEqual(status["value"]["trace"], withdrawn["value"]["trace"])

    def management_accounts(self):
        owners = ["management-guest", "management-other"]
        for visitor in owners:
            self.assertEqual(self.probe("verify", visitor)["status"], 200)
            self.assertEqual(self.probe("session", visitor)["status"], 200)
        return [(visitor, self.quota_per_guest) for visitor in owners]

    def assert_busy_turns_keep_allowance(self, account, allowance):
        """A turn the API never ran gives its counted quota back."""
        before = self.counter_snapshot()
        calls = self.calls()
        busy = self.fixture_root / "turn-busy"
        busy.touch()
        try:
            # More busy replies than the allowance: none may use it up, and
            # none advances the session.
            for _ in range(allowance + 1):
                response = self.probe(
                    "turn", account, {"query": "氣候", "version": 0}
                )
                self.assertEqual(response["status"], 429, response)
                self.assertEqual(response["value"]["error"]["code"], "busy")
                self.assertEqual(response["retry_after"], ["1"])
        finally:
            busy.unlink()
        self.assertEqual(self.calls(), calls)
        # Refunds run just after each reply; a key first made by these
        # turns must fall back to zero.
        expected = {
            key: before.get(key, 0)
            for key in self.counter_snapshot()
            if "/routes/turn:" in key
        }
        deadline = time.monotonic() + 5
        while True:
            now = {
                key: value
                for key, value in self.counter_snapshot().items()
                if "/routes/turn:" in key
            }
            if now == expected or time.monotonic() > deadline:
                break
            time.sleep(0.2)
        self.assertEqual(now, expected)

    def exhaust_turn_allowances(self, owners):
        for account, allowance in owners:
            self.assertEqual(
                self.probe("verify", account, {"renew": True})["status"], 200
            )
            self.assert_busy_turns_keep_allowance(account, allowance)
            for version in range(allowance):
                response = self.probe(
                    "turn", account, {"query": "氣候", "version": version}
                )
                self.assertEqual(response["status"], 200, response)
            response = self.probe(
                "turn", account, {"query": "氣候", "version": allowance}
            )
            self.assertEqual(response["status"], 429, response)
            self.assertEqual(
                response["value"]["error"]["code"], "guest_quota_exceeded"
            )

    def assert_management_denials(self, owner, other):
        for action in ("session-status", "session-withdraw"):
            for options, expected in (
                ({"token_account": None}, (401,)),
                ({"token": "invalid-browser-token"}, (401, 410)),
                ({"token": "test-session-00000000"}, (401, 410)),
                ({"origin": "https://other.example"}, (403,)),
                ({"query": "?unexpected=1"}, (400,)),
            ):
                response = self.management(action, owner, options)
                self.assertIn(response["status"], expected, response)
            for account in (other, "management-anonymous"):
                response = self.management(
                    action, account, {"token_account": owner, "spoof": True}
                )
                expected = 410 if account == other else 403
                self.assertEqual(response["status"], expected, response)
        for options, expected in (
            ({"origin": None}, 403),
            ({"body": {"capture": True}}, 422),
            ({"body": {"capture": False, "extra": True}}, 422),
        ):
            response = self.management("session-withdraw", owner, options)
            self.assertEqual(response["status"], expected, response)
        for method in ("HEAD", "PUT", "OPTIONS"):
            response = self.management(
                "session-status", owner, {"method": method}
            )
            self.assertIn(response["status"], (404, 405), response)

    def expired_challenge_management(self, owners):
        time.sleep(11)
        for account, _ in owners:
            self.assert_disabled_management(account)
        owner, allowance = owners[0]
        for action, payload in (
            ("session", None),
            ("turn", {"query": "氣候", "version": allowance}),
        ):
            response = self.probe(action, owner, payload)
            self.assertEqual(response["status"], 403, response)
            self.assertEqual(
                response["value"]["error"]["code"], "challenge_required"
            )
        deleted = self.management("session-delete", owner)
        self.assertEqual(deleted["status"], 200, deleted)
        self.assertEqual(self.probe("verify", owner)["status"], 200)
        self.assertEqual(self.probe("session", owner)["status"], 200)

    def redis_down_management(self, owners):
        self.compose("stop", "--timeout", "2", "quota-redis", timeout=15)
        for account, _ in owners:
            self.assert_disabled_management(account)
        owner, allowance = owners[0]
        for action, payload in (
            ("session", None),
            ("turn", {"query": "氣候", "version": allowance}),
        ):
            self.assertEqual(
                self.probe("verify", owner, {"renew": True})["status"], 200
            )
            response = self.probe(action, owner, payload)
            self.assert_admission_unavailable(response)
        self.assertEqual(
            self.management("session-delete", owner)["status"], 200
        )

    def test_session_management_keeps_identity_and_quota_boundaries(self):
        owners = self.management_accounts()
        owner = owners[0][0]
        self.assert_disabled_management(owner)
        self.assertEqual(
            self.management("session-delete", owner)["status"], 200
        )
        self.assertEqual(self.probe("session", owner)["status"], 200)
        for account, _ in owners[1:]:
            self.assert_disabled_management(account)
        self.exhaust_turn_allowances(owners)
        before = self.counter_snapshot()
        for route in ("turn", "session-create"):
            prefix = f"plugin-limit-count:v1:/routes/{route}:"
            self.assertTrue(any(key.startswith(prefix) for key in before))
        calls = self.calls()
        for account, _ in owners:
            self.assert_disabled_management(account)
        self.assert_management_denials(owner, owners[-1][0])
        self.assertEqual(self.counter_snapshot(), before)
        self.assertEqual(self.calls(), calls)
        self.redis_down_management(owners)
        self.assertEqual(self.calls(), calls)
