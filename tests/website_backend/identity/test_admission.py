"""Check public network keys, busy turns and refunds to the entrance."""

from dataclasses import replace
from unittest.mock import patch

from depositarai.website_backend.app import create_app
from depositarai.website_backend.upstream import UpstreamError
from tests.support.asgi_client import ASGITestClient
from tests.support.web_support import ALICE, BOB, SETTINGS, public_headers

from .fixtures import NONCE, PROOF, PublicIdentityFixture


class PublicIdentityHTTPTests(PublicIdentityFixture):
    def test_anonymous_sessions_are_capped_per_network_and_refunded(self):
        self.store.network_capacity = 1
        network = "203.0.113.0/24"

        def create(subject, where=network):
            return self.client.post(
                "/api/session",
                json={},
                headers={
                    **public_headers(subject=subject),
                    "X-Depositar-Client-Network": where,
                    "X-Depositar-Quota-Nonce": NONCE,
                },
            )

        self.assertEqual(create(ALICE).status_code, 200)
        refused = create(BOB)
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(refused.json()["error"]["code"], "session_capacity")
        # Nothing was created, so the entrance may release its count.
        self.assertEqual(refused.headers["x-depositar-quota-refund"], PROOF)
        self.assertEqual(create(BOB, where="198.51.100.0/24").status_code, 200)
        self.assertEqual(len(self.store.items), 2)

    def test_two_running_searches_refuse_a_third_and_refund_it(self):
        for _ in range(2):
            token = self.store.create("guest:" + ALICE)
            self.store.begin(token, 0, "guest:" + ALICE)
        response = self.client.post(
            "/api/session",
            json={},
            headers={**self.headers, "X-Depositar-Quota-Nonce": NONCE},
        )
        self.assertEqual(429, response.status_code)
        self.assertEqual("session_busy", response.json()["error"]["code"])
        # Nothing was created, so the entrance may release its count.
        self.assertEqual(PROOF, response.headers["x-depositar-quota-refund"])
        self.assertEqual(self.upstream.calls, [])

    def test_entrance_network_reaches_the_api_only_as_an_opaque_key(self):
        owners = {
            ALICE: (self.store.create("guest:" + ALICE), self.headers),
            BOB: (
                self.store.create("guest:" + BOB),
                public_headers(subject=BOB),
            ),
        }
        for subject, network in (
            (ALICE, "203.0.113.0/24"),
            (BOB, "203.0.113.0/24"),
            (ALICE, "2001:db8:abcd::/48"),
            (BOB, None),
        ):
            token, headers = owners[subject]
            headers = {**headers, "Authorization": "Bearer " + token}
            if network is None:
                del headers["X-Depositar-Client-Network"]
            else:
                headers["X-Depositar-Client-Network"] = network
            response = self.client.post(
                "/api/turn",
                json={
                    "query": "氣候",
                    "version": self.store.items[token].version,
                },
                headers=headers,
            )
            self.assertEqual(
                response.status_code,
                401 if network is None else 200,
                response.text,
            )
        keys = self.upstream.networks
        # Owners in one network share a key; another network differs.
        self.assertEqual(keys[0], keys[1])
        self.assertEqual(keys[0], self.store.network_key("203.0.113.0/24"))
        self.assertNotEqual(keys[0], keys[2])
        self.assertEqual(len(keys), 3)
        for key in keys:
            self.assertRegex(key, "^[0-9a-f]{64}$")
        self.assertNotEqual(self.upstream.clients[0], self.upstream.clients[1])

    def test_malformed_entrance_network_fails_closed(self):
        token = self.store.create("guest:" + ALICE)
        network = "X-Depositar-Client-Network"
        for headers in (
            [(network, "203.0.113.7/24")],
            [(network, "203.0.113.0")],
            [(network, "2001:DB8::/48")],
            [(network, "2001:0db8::/48")],
            [(network, "2001:db8::/56")],
            [(network, "203.0.113.0/24 ")],
            [(network, "example.test/24")],
            [(network, "1" * 65)],
            [(network, "203.0.113.0/24"), (network, "198.51.100.0/24")],
        ):
            with self.subTest(headers=headers):
                response = self.turn(token, headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    response.json()["error"]["code"],
                    "authentication_required",
                )
        self.assertEqual(self.upstream.calls, [])

    def test_busy_follow_ups_refund_each_attempt_and_keep_the_search(self):
        owner = "guest:" + ALICE
        token = self.store.create(owner)
        first = self.turn(token)
        self.assertEqual(first.status_code, 200)
        state = self.store.get(token, owner).state.model_dump()
        self.assertEqual(state["formats"]["include"], ["CSV"])

        self.upstream.error = UpstreamError(429, 7)
        for attempt in range(4):
            headers = [
                ("X-Depositar-Quota-Nonce", NONCE),
                ("X-Search-Turn", f"1:{attempt:032x}"),
            ]
            reply = self.turn(token, 1, headers, query="只要 2024 年")
            self.assertEqual(reply.status_code, 429)
            self.assertEqual(reply.json()["error"]["code"], "busy")
            self.assertEqual(reply.headers["retry-after"], "7")
            self.assertEqual(reply.headers["x-depositar-quota-refund"], PROOF)
            session = self.store.get(token, owner)
            self.assertFalse(session.busy)
            self.assertEqual(session.version, 1)
            self.assertEqual(session.state.model_dump(), state)

        self.upstream.error = None
        retry = self.turn(token, 1, query="只要 2024 年")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json()["version"], 2)
        self.assertEqual(self.upstream.calls[-1]["state"], state)
        self.assertNotIn("x-depositar-quota-refund", retry.headers)

    def test_busy_after_a_subject_check_does_not_refund_the_quota(self):
        token = self.store.create("guest:" + ALICE)
        self.upstream.error = UpstreamError(429, 7, charged=True)
        response = self.turn(
            token, headers=[("X-Depositar-Quota-Nonce", NONCE)]
        )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "7")
        self.assertNotIn("x-depositar-quota-refund", response.headers)

    def test_only_busy_turns_prove_the_entrance_nonce(self):
        token = self.store.create("guest:" + ALICE)
        nonce = [("X-Depositar-Quota-Nonce", NONCE)]
        self.upstream.error = UpstreamError(429, 7)
        response = self.turn(token, headers=nonce)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], "busy")
        self.assertEqual(response.headers["x-depositar-quota-refund"], PROOF)
        for headers in (
            [],
            [("X-Depositar-Quota-Nonce", NONCE.upper())],
            [("X-Depositar-Quota-Nonce", NONCE[:-1])],
            [("X-Depositar-Quota-Nonce", NONCE + "0")],
            nonce * 2,
        ):
            with self.subTest(headers=headers):
                response = self.turn(token, headers=headers)
                self.assertEqual(response.status_code, 429)
                self.assertNotIn("x-depositar-quota-refund", response.headers)
        # Turns that ran, failed upstream or never started for another
        # reason keep their quota.
        self.store.get(token, "guest:" + ALICE).busy = True
        response = self.turn(token, headers=nonce)
        self.assertEqual(response.json()["error"]["code"], "session_busy")
        self.assertNotIn("x-depositar-quota-refund", response.headers)
        self.store.get(token, "guest:" + ALICE).busy = False
        for error, status in ((UpstreamError(), 503), (None, 200)):
            self.upstream.error = error
            response = self.turn(token, headers=nonce)
            self.assertEqual(response.status_code, status, response.text)
            self.assertNotIn("x-depositar-quota-refund", response.headers)
        # A plain search when the line was full ran, so it is one turn.
        self.upstream.status = "degraded"
        response = self.turn(token, 1, nonce)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["result"]["status"], "degraded")
        self.assertNotIn("x-depositar-quota-refund", response.headers)

    def test_condition_turn_uses_public_admission_and_the_same_quota_proof(
        self,
    ):
        self.assert_public_condition_turn(
            {
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "mode": "any",
                    "values": ["CSV"],
                },
            }
        )

    def test_repeat_uses_public_admission_and_refunds_only_when_busy(self):
        self.assert_public_condition_turn({"op": "repeat"})

    def assert_public_condition_turn(self, edit):
        token = self.store.create("guest:" + ALICE)
        session = self.store.get(token, "guest:" + ALICE)
        session.state.topic = "氣候"
        headers = {
            **self.headers,
            "Authorization": "Bearer " + token,
            "X-Depositar-Quota-Nonce": NONCE,
            "X-Depositar-Client-Network": "192.0.2.0/24",
        }
        body = {"version": 0, "edit": edit}
        for error, status in ((UpstreamError(429, 7), 429), (None, 200)):
            self.upstream.error = error
            response = self.client.post(
                "/api/turn", json=body, headers=headers
            )
            self.assertEqual(status, response.status_code, response.text)
            self.assertEqual(
                PROOF if status == 429 else None,
                response.headers.get("x-depositar-quota-refund"),
            )
        self.assertEqual(
            [self.store.client_key(session)] * 2, self.upstream.clients
        )
        self.assertEqual(
            [self.store.network_key("192.0.2.0/24")] * 2,
            self.upstream.networks,
        )
        self.assertEqual(1, session.version)

    def test_website_capacity_busy_also_proves_the_nonce(self):
        with patch("depositarai.website_backend.app.UPSTREAM_TURNS", 0):
            client = ASGITestClient(
                create_app(
                    replace(SETTINGS, edge_secret_file=self.secret),
                    self.upstream,
                    self.store,
                ),
                raise_app_exceptions=False,
            )
        self.addCleanup(client.close)
        token = self.store.create("guest:" + ALICE)
        response = client.post(
            "/api/turn",
            json={"query": "氣候", "version": 0},
            headers={
                **self.headers,
                "Authorization": "Bearer " + token,
                "X-Depositar-Quota-Nonce": NONCE,
            },
        )
        self.assertEqual(response.json()["error"]["code"], "busy")
        self.assertEqual(response.headers["x-depositar-quota-refund"], PROOF)
        self.assertEqual(self.upstream.calls, [])
