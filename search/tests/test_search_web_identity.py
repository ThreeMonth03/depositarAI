"""Authenticated entrance cannot allocate or use another caller's session."""

import copy
from dataclasses import replace
import hashlib
import hmac
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from search.tests.asgi_client import ASGITestClient
from search.tests.public_entry.networks import CLIENT_NETWORKS, REFUSED

from search.tests.web_support import FakeUpstream, ORIGIN, SETTINGS
from search.trace.contract import NOTICE_VERSION
from search.web.app import create_app
from search.web.identity import EdgeIdentity, Principal, client_network
from search.web.sessions import SessionError, Sessions
from search.web.upstream import UpstreamError, WebSettings


KEY = "d" * 64
ALICE, BOB = "a" * 64, "b" * 64
NONCE = "0123456789abcdef" * 2
PROOF = hmac.new(
    KEY.encode(), b"depositar-quota-refund:" + NONCE.encode(), hashlib.sha256
).hexdigest()


def public_headers(*, kind="user", subject=ALICE, mode="login_required"):
    return {
        "Origin": ORIGIN,
        "X-Depositar-Subject": subject,
        "X-Depositar-Edge-Key": KEY,
        "X-Depositar-Principal-Kind": kind,
        "X-Depositar-Access-Mode": mode,
        "X-Depositar-Turn-Limit": "10",
        "X-Depositar-Window-Seconds": "86400",
        # The guest-only entrance always reports the source network.
        **(
            {"X-Depositar-Client-Network": "192.0.2.0/24"}
            if mode == "anonymous"
            else {}
        ),
    }


def access_payload(*, kind="user", subject=ALICE, mode="login_required"):
    return {
        "mode": mode,
        "principal": {"kind": kind, "id": subject},
        "can_search": True,
        "login_url": "/auth/login"
        if kind == "guest" and mode == "mixed"
        else None,
        "logout_url": "/auth/logout" if kind == "user" else None,
        "limits": {"turns": 10, "window_seconds": 86400},
        "trace_policy": {
            "available": False,
            "notice_version": "search-trace-v2",
            "retention_days": 7.0,
        },
    }


class ClientNetworkContractTests(unittest.TestCase):
    """The website accepts exactly the networks the entrance reports.

    The entrance's real identity adapter must produce the same samples; see
    tests.integration.public_entry.test_identity_adapter.
    """

    def test_every_reported_network_is_accepted_unchanged(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        secret = Path(directory.name) / "edge-key"
        secret.write_text(KEY + "\n")
        secret.chmod(0o600)
        identity = EdgeIdentity(secret)
        for address, network in CLIENT_NETWORKS:
            header = [(b"x-depositar-client-network", network.encode())]
            with self.subTest(address=address):
                self.assertEqual(client_network(header), network)
                headers = [
                    (name.lower().encode(), value.encode())
                    for name, value in public_headers(
                        kind="guest", mode="anonymous"
                    ).items()
                    if name != "X-Depositar-Client-Network"
                ]
                access = identity.authenticate(headers + header)
                self.assertEqual(access.network, network)
                # The guest-only entrance must report the network.
                with self.assertRaises(SessionError):
                    identity.authenticate(headers)

    def test_other_networks_are_refused(self):
        for value in REFUSED:
            with (
                self.subTest(value=value),
                self.assertRaises(ValueError),
            ):
                client_network(
                    [(b"x-depositar-client-network", value.encode())]
                )


class PrincipalTests(unittest.TestCase):
    def test_public_kinds_cannot_collide_or_become_private(self):
        self.assertEqual(Principal("private").owner, None)
        self.assertEqual(Principal("guest", ALICE).owner, "guest:" + ALICE)
        self.assertEqual(Principal("user", ALICE).owner, "user:" + ALICE)
        for kind, subject in (
            ("private", ALICE),
            ("guest", None),
            ("user", "a" * 63),
            ("user", "A" * 64),
            ("operator", ALICE),
        ):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                Principal(kind, subject)

    def test_private_identity_never_proves_a_refund(self):
        headers = [(b"x-depositar-quota-nonce", NONCE.encode())]
        self.assertIsNone(EdgeIdentity().refund_proof(headers))

    def test_private_identity_ignores_untrusted_public_headers(self):
        headers = [
            (name.lower().encode(), value.encode())
            for name, value in public_headers().items()
        ]
        access = EdgeIdentity().authenticate(headers)
        self.assertEqual(access.principal, Principal("private"))
        self.assertEqual(access.mode, "private")
        self.assertEqual(
            access.payload(),
            {
                "mode": "private",
                "principal": {"kind": "private", "id": None},
                "can_search": True,
                "login_url": None,
                "logout_url": None,
                "limits": {"turns": None, "window_seconds": None},
            },
        )


class OwnerSessionTests(unittest.TestCase):
    def test_other_owner_cannot_read_begin_or_delete(self):
        store = Sessions()
        token = store.create(ALICE)
        for owner in (BOB, None):
            for operation in (
                lambda: store.get(token, owner),
                lambda: store.begin(token, 0, owner),
                lambda: store.get("missing", owner),
            ):
                with self.assertRaises(SessionError) as caught:
                    operation()
                self.assertEqual(
                    (caught.exception.status, caught.exception.code),
                    (410, "session_expired"),
                )
            store.delete(token, owner)
            self.assertIn(token, store.items)
        self.assertFalse(store.get(token, ALICE).busy)
        store.delete(token, ALICE)
        self.assertNotIn(token, store.items)

    def test_busy_sessions_count_against_owner_capacity(self):
        store = Sessions()
        first = store.create(ALICE)
        store.begin(first, 0, ALICE)
        second = store.create(ALICE)
        with self.assertRaises(SessionError) as caught:
            store.create(ALICE)
        self.assertEqual(caught.exception.code, "session_capacity")
        self.assertEqual(store.get(first, ALICE).busy, True)
        self.assertIsNotNone(store.create(BOB))
        store.delete(second, ALICE)
        self.assertIsNotNone(store.create(ALICE))

    def test_expiry_releases_owner_capacity_and_keeps_absolute_ttl(self):
        now = [0]
        store = Sessions(owner_capacity=1, ttl=10, clock=lambda: now[0])
        first = store.create(ALICE)
        now[0] = 9
        store.get(first, ALICE)
        with self.assertRaises(SessionError):
            store.create(ALICE)
        now[0] = 10
        self.assertNotEqual(store.create(ALICE), first)

    def test_a_capped_network_holds_only_its_share_of_sessions(self):
        store = Sessions(network_capacity=2)
        for subject in (ALICE, BOB):
            store.create("guest:" + subject, network="203.0.113.0/24")
        with self.assertRaises(SessionError) as caught:
            store.create("guest:" + "c" * 64, network="203.0.113.0/24")
        self.assertEqual(caught.exception.code, "session_capacity")
        # Another network, or a session without a capped network, still fits.
        self.assertIsNotNone(
            store.create("guest:" + "c" * 64, network="198.51.100.0/24")
        )
        self.assertIsNotNone(store.create("guest:" + "e" * 64))
        # The store keeps only an opaque key of the network.
        self.assertNotIn(
            "203.0.113.0/24",
            {session.network for session in store.items.values()},
        )

    def test_private_capacity_remains_unchanged(self):
        store = Sessions(capacity=3)
        for _ in range(3):
            store.create()
        with self.assertRaises(SessionError):
            store.create()

    def test_inflight_owner_capacity_survives_expiry_and_delete_attempt(self):
        now = [0]
        store = Sessions(owner_capacity=1, ttl=10, clock=lambda: now[0])
        token = store.create(ALICE)
        session = store.begin(token, 0, ALICE)
        with self.assertRaises(SessionError) as caught:
            store.delete(token, ALICE)
        self.assertEqual(caught.exception.code, "session_busy")
        store.delete(token, BOB)
        now[0] = 10
        with self.assertRaises(SessionError) as caught:
            store.get(token, ALICE)
        self.assertEqual(caught.exception.code, "session_expired")
        with self.assertRaises(SessionError) as caught:
            store.create(ALICE)
        self.assertEqual(caught.exception.code, "session_capacity")
        session.busy = False
        self.assertNotEqual(store.create(ALICE), token)


class PublicIdentityHTTPTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.secret = Path(directory.name) / "edge-key"
        self.secret.write_text(KEY + "\n")
        self.secret.chmod(0o600)
        self.store, self.upstream = Sessions(), FakeUpstream()
        self.client = ASGITestClient(
            create_app(
                replace(SETTINGS, edge_secret_file=self.secret),
                self.upstream,
                self.store,
            ),
            raise_app_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.headers = public_headers()

    def test_missing_bad_and_duplicate_identity_never_allocate_or_infer(self):
        identity = {
            name: value
            for name, value in self.headers.items()
            if name != "Origin"
        }
        invalid = [{}]
        for name in identity:
            invalid.append(
                {key: value for key, value in identity.items() if key != name}
            )
            invalid.append([*identity.items(), (name, identity[name])])
        for name, value in (
            ("X-Depositar-Subject", "A" * 64),
            ("X-Depositar-Subject", "a" * 63),
            ("X-Depositar-Edge-Key", "e" * 64),
            ("X-Depositar-Principal-Kind", "private"),
            ("X-Depositar-Principal-Kind", "guest"),
            ("X-Depositar-Principal-Kind", "admin"),
            ("X-Depositar-Access-Mode", "private"),
            ("X-Depositar-Access-Mode", "invalid"),
            # The guest-only mode has no users.
            ("X-Depositar-Access-Mode", "anonymous"),
            ("X-Depositar-Turn-Limit", "0"),
            ("X-Depositar-Turn-Limit", "10001"),
            ("X-Depositar-Turn-Limit", "01"),
            ("X-Depositar-Turn-Limit", "1.0"),
            ("X-Depositar-Turn-Limit", "1" * 1000),
            ("X-Depositar-Window-Seconds", "59"),
            ("X-Depositar-Window-Seconds", "604801"),
            ("X-Depositar-Window-Seconds", "+60"),
        ):
            invalid.append({**identity, name: value})
        for identity in invalid:
            headers = [("Origin", ORIGIN), *dict_or_pairs(identity)]
            for path in ("/api/session", "/api/turn"):
                with self.subTest(identity=identity, path=path):
                    response = self.client.post(path, json={}, headers=headers)
                    self.assertEqual(response.status_code, 401, response.text)
                    self.assertEqual(
                        response.json()["error"]["code"],
                        "authentication_required",
                    )
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_access_has_no_session_or_model_side_effect(self):
        for headers in (
            self.headers,
            {
                key: value
                for key, value in self.headers.items()
                if key != "Origin"
            },
        ):
            response = self.client.get("/api/access", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), access_payload())
        self.assertEqual(self.client.get("/api/access").status_code, 401)
        for origin in ("https://evil.example", "null"):
            response = self.client.get(
                "/api/access", headers={**self.headers, "Origin": origin}
            )
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_non_post_bodies_do_not_bypass_origin_or_identity_checks(self):
        for method, path in (
            ("GET", "/api/access"),
            ("HEAD", "/api/access"),
            ("DELETE", "/api/session"),
        ):
            for headers, status in (
                ({"Origin": ORIGIN}, 401),
                ({**self.headers, "Origin": "https://evil.example"}, 403),
            ):
                with self.subTest(method=method, status=status):
                    response = self.client.request(
                        method, path, content=b"x", headers=headers
                    )
                    self.assertEqual(response.status_code, status)
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_public_page_and_health_do_not_require_identity(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertNotEqual(self.client.get("/").status_code, 401)

    def test_same_session_token_is_not_usable_by_another_owner(self):
        response = self.client.post(
            "/api/session", json={}, headers=self.headers
        )
        self.assertEqual(response.status_code, 200)
        token = response.json()["token"]
        bob = {
            **self.headers,
            "X-Depositar-Subject": BOB,
            "Authorization": "Bearer " + token,
        }
        response = self.client.post(
            "/api/turn", json={"query": "氣候", "version": 0}, headers=bob
        )
        self.assertEqual(response.status_code, 410, response.text)
        self.assertEqual(self.upstream.calls, [])
        self.assertEqual(
            self.client.delete("/api/session", headers=bob).status_code, 200
        )
        self.assertIn(token, self.store.items)
        response = self.client.post(
            "/api/turn",
            json={"query": "氣候", "version": 0},
            headers={**self.headers, "Authorization": "Bearer " + token},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.store.get(token, "user:" + ALICE).version, 1)

    def test_mixed_access_reports_guest_or_user_without_allocating_session(
        self,
    ):
        for kind in ("guest", "user"):
            headers = public_headers(kind=kind, mode="mixed")
            response = self.client.get("/api/access", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json(), access_payload(kind=kind, mode="mixed")
            )
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_anonymous_access_reports_a_guest_without_login_or_logout(self):
        headers = public_headers(kind="guest", mode="anonymous")
        response = self.client.get("/api/access", headers=headers)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            payload, access_payload(kind="guest", mode="anonymous")
        )
        self.assertEqual(
            (payload["mode"], payload["login_url"], payload["logout_url"]),
            ("anonymous", None, None),
        )
        response = self.client.post("/api/session", json={}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.store.get(response.json()["token"], "guest:" + ALICE)
        self.assertEqual(self.upstream.calls, [])

    def test_public_policy_limits_are_validated_and_remain_descriptive(self):
        for turns, window in ((1, 60), (10000, 604800)):
            headers = {
                **self.headers,
                "X-Depositar-Turn-Limit": str(turns),
                "X-Depositar-Window-Seconds": str(window),
            }
            response = self.client.get("/api/access", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json()["limits"],
                {"turns": turns, "window_seconds": window},
            )
            self.assertTrue(response.json()["can_search"])
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_login_logout_or_account_switch_cannot_rebind_an_existing_session(
        self,
    ):
        for kind in ("guest", "user"):
            original = public_headers(kind=kind, mode="mixed")
            response = self.client.post(
                "/api/session", json={}, headers=original
            )
            self.assertEqual(response.status_code, 200)
            token = response.json()["token"]
            for next_kind, subject in (
                ("guest", BOB),
                ("user", BOB),
                ("user" if kind == "guest" else "guest", ALICE),
            ):
                headers = {
                    **public_headers(
                        kind=next_kind, subject=subject, mode="mixed"
                    ),
                    "Authorization": "Bearer " + token,
                }
                response = self.client.post(
                    "/api/turn",
                    json={"query": "氣候", "version": 0},
                    headers=headers,
                )
                self.assertEqual(response.status_code, 410)
                self.assertEqual(
                    self.client.delete(
                        "/api/session", headers=headers
                    ).status_code,
                    200,
                )
                self.assertIn(token, self.store.items)
            self.assertEqual(
                self.store.get(token, f"{kind}:" + ALICE).version, 0
            )
        self.assertEqual(self.upstream.calls, [])

    def test_guest_capacity_and_reset_do_not_affect_other_guest(self):
        alice, bob = (
            public_headers(kind="guest", subject=subject, mode="mixed")
            for subject in (ALICE, BOB)
        )
        bob_token = self.client.post(
            "/api/session", json={}, headers=bob
        ).json()["token"]
        tokens = [
            self.client.post("/api/session", json={}, headers=alice).json()[
                "token"
            ]
            for _ in range(2)
        ]
        response = self.client.post("/api/session", json={}, headers=alice)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], "session_capacity")
        self.assertEqual(
            self.client.delete(
                "/api/session",
                headers={**alice, "Authorization": "Bearer " + bob_token},
            ).status_code,
            200,
        )
        self.assertIn(bob_token, self.store.items)
        self.client.delete(
            "/api/session",
            headers={**alice, "Authorization": "Bearer " + tokens[0]},
        )
        replacement = self.client.post(
            "/api/session", json={}, headers=alice
        ).json()["token"]
        self.assertNotEqual(replacement, tokens[0])
        self.assertEqual(
            self.store.get(replacement, "guest:" + ALICE).state.topic, ""
        )
        self.assertIsNotNone(self.store.get(bob_token, "guest:" + BOB))
        self.assertEqual(self.upstream.calls, [])

    def test_anonymous_sessions_are_capped_per_network_and_refunded(self):
        self.store.network_capacity = 1
        network = "203.0.113.0/24"

        def create(subject, mode="anonymous", where=network):
            return self.client.post(
                "/api/session",
                json={},
                headers={
                    **public_headers(kind="guest", subject=subject, mode=mode),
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
        # Accounts and the login modes keep only the site and owner bounds.
        self.assertEqual(create("c" * 64, mode="mixed").status_code, 200)
        self.assertEqual(len(self.store.items), 3)

    def test_owner_capacity_is_enforced_before_model_calls(self):
        for _ in range(2):
            self.assertEqual(
                self.client.post(
                    "/api/session", json={}, headers=self.headers
                ).status_code,
                200,
            )
        response = self.client.post(
            "/api/session", json={}, headers=self.headers
        )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], "session_capacity")
        self.assertEqual(self.upstream.calls, [])

    def test_exact_origin_still_applies_after_authentication(self):
        for origin in ("https://evil.example", "null", None):
            headers = dict(self.headers)
            if origin is None:
                headers.pop("Origin")
            else:
                headers["Origin"] = origin
            self.assertEqual(
                self.client.post(
                    "/api/session", json={}, headers=headers
                ).status_code,
                403,
            )
        self.assertEqual(self.store.items, {})

    def turn(self, token, version=0, headers=()):
        return self.client.post(
            "/api/turn",
            json={"query": "氣候", "version": version},
            headers=[
                *self.headers.items(),
                ("Authorization", "Bearer " + token),
                *headers,
            ],
        )

    def test_entrance_network_reaches_the_api_only_as_an_opaque_key(self):
        owners = {
            ALICE: (self.store.create("user:" + ALICE), self.headers),
            BOB: (
                self.store.create("guest:" + BOB),
                public_headers(kind="guest", subject=BOB, mode="mixed"),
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
            if network is not None:
                headers["X-Depositar-Client-Network"] = network
            response = self.client.post(
                "/api/turn",
                json={
                    "query": "氣候",
                    "version": self.store.items[token].version,
                },
                headers=headers,
            )
            self.assertEqual(response.status_code, 200, response.text)
        keys = self.upstream.networks
        # Owners in one network share a key; another network differs, and
        # a request without the header keeps fairness between owners only.
        self.assertEqual(keys[0], keys[1])
        self.assertEqual(keys[0], self.store.network_key("203.0.113.0/24"))
        self.assertNotEqual(keys[0], keys[2])
        self.assertIsNone(keys[3])
        for key in keys[:3]:
            self.assertRegex(key, "^[0-9a-f]{64}$")
        self.assertNotEqual(self.upstream.clients[0], self.upstream.clients[1])

    def test_malformed_entrance_network_fails_closed(self):
        token = self.store.create("user:" + ALICE)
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

    def test_only_busy_turns_prove_the_entrance_nonce(self):
        token = self.store.create("user:" + ALICE)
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
        self.store.get(token, "user:" + ALICE).busy = True
        response = self.turn(token, headers=nonce)
        self.assertEqual(response.json()["error"]["code"], "session_busy")
        self.assertNotIn("x-depositar-quota-refund", response.headers)
        self.store.get(token, "user:" + ALICE).busy = False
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

    def test_website_capacity_busy_also_proves_the_nonce(self):
        with patch("search.web.app.UPSTREAM_TURNS", 0):
            client = ASGITestClient(
                create_app(
                    replace(SETTINGS, edge_secret_file=self.secret),
                    self.upstream,
                    self.store,
                ),
                raise_app_exceptions=False,
            )
        self.addCleanup(client.close)
        token = self.store.create("user:" + ALICE)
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

    def test_session_management_keeps_public_owner_and_search_state(self):
        for kind, mode in (
            ("user", "login_required"),
            ("guest", "mixed"),
            ("user", "mixed"),
        ):
            identity = public_headers(kind=kind, mode=mode)
            count = len(self.store.items)
            unavailable = self.client.post(
                "/api/session",
                json={"capture": True, "notice_version": NOTICE_VERSION},
                headers=identity,
            )
            self.assertEqual(unavailable.status_code, 503)
            self.assertEqual(len(self.store.items), count)
            created = self.client.post(
                "/api/session", json={}, headers=identity
            )
            self.assertEqual(created.status_code, 200)
            token = created.json()["token"]
            session = self.store.get(token, kind + ":" + ALICE)
            session.version = 3
            session.state.topic = "synthetic private topic"
            session.pending = "synthetic private refinement"
            before = copy.deepcopy(self.store.items)
            headers = {**identity, "Authorization": "Bearer " + token}
            read_headers = {
                name: value
                for name, value in headers.items()
                if name != "Origin"
            }
            read = self.client.get("/api/session", headers=read_headers)
            self.assertEqual(read.status_code, 200)
            self.assertEqual(set(read.json()), {"trace"})
            self.assertFalse(read.json()["trace"]["enabled"])
            self.assertIsNone(read.json()["trace"]["test_session_id"])
            self.assertEqual(
                read.json()["trace"]["capture_status"], "disabled"
            )
            self.assertNotIn("synthetic private", read.text)
            withdrawn = self.client.request(
                "PATCH",
                "/api/session",
                json={"capture": False},
                headers=headers,
            )
            self.assertEqual(withdrawn.status_code, 200)
            self.assertEqual(withdrawn.json(), read.json())
            for other_kind, subject in (
                (kind, BOB),
                ("guest" if kind == "user" else "user", ALICE),
            ):
                other = {
                    **public_headers(
                        kind=other_kind, subject=subject, mode="mixed"
                    ),
                    "Authorization": "Bearer " + token,
                }
                for method in ("GET", "PATCH"):
                    payload = (
                        {"json": {"capture": False}}
                        if method == "PATCH"
                        else {}
                    )
                    denied = self.client.request(
                        method, "/api/session", headers=other, **payload
                    )
                    self.assertEqual(denied.status_code, 410)
            self.assertEqual(self.store.items, before)
        self.assertEqual(self.upstream.calls, [])

    def test_session_management_rejects_untrusted_identity_and_tokens(self):
        token = self.client.post(
            "/api/session", json={}, headers=self.headers
        ).json()["token"]
        headers = {**self.headers, "Authorization": "Bearer " + token}
        before = copy.deepcopy(self.store.items)
        for method in ("GET", "PATCH"):
            payload = {"json": {"capture": False}} if method == "PATCH" else {}
            for invalid, status in (
                (
                    {
                        "Origin": ORIGIN,
                        "Authorization": headers["Authorization"],
                    },
                    401,
                ),
                ({**headers, "X-Depositar-Edge-Key": "e" * 64}, 401),
                ([*headers.items(), ("X-Depositar-Subject", ALICE)], 401),
                (
                    [
                        *headers.items(),
                        ("Authorization", headers["Authorization"]),
                    ],
                    400,
                ),
                (self.headers, 401),
                ({**headers, "Authorization": "Bearer " + "0" * 43}, 410),
                ({**headers, "Authorization": "Bearer " + "f" * 32}, 401),
            ):
                with self.subTest(method=method, status=status):
                    response = self.client.request(
                        method, "/api/session", headers=invalid, **payload
                    )
                    self.assertEqual(response.status_code, status)
        self.assertEqual(self.store.items, before)
        self.store.items[token].expires = 0
        for method in ("GET", "PATCH"):
            payload = {"json": {"capture": False}} if method == "PATCH" else {}
            self.assertEqual(
                self.client.request(
                    method, "/api/session", headers=headers, **payload
                ).status_code,
                410,
            )
        self.assertNotIn(token, self.store.items)
        self.assertEqual(self.upstream.calls, [])

    def test_session_management_preserves_origin_query_and_body_limits(self):
        token = self.client.post(
            "/api/session", json={}, headers=self.headers
        ).json()["token"]
        headers = {
            **self.headers,
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        }
        without_origin = {
            name: value for name, value in headers.items() if name != "Origin"
        }
        before = copy.deepcopy(self.store.items)
        choice = b'{"capture":false}'
        for method, path, body, supplied, status in (
            ("GET", "/api/session?unexpected=1", b"", headers, 400),
            ("GET", "/api/session", b"x", headers, 400),
            ("GET", "/api/session", b"", {**headers, "Origin": "null"}, 403),
            ("PATCH", "/api/session", choice, without_origin, 403),
            (
                "PATCH",
                "/api/session",
                choice,
                {**headers, "Origin": "null"},
                403,
            ),
            ("PATCH", "/api/session?unexpected=1", choice, headers, 400),
            ("PATCH", "/api/session", b"{", headers, 400),
            ("PATCH", "/api/session", b" " * 4097, headers, 413),
            ("PATCH", "/api/session", b'{"capture":true}', headers, 422),
            (
                "PATCH",
                "/api/session",
                choice,
                {**headers, "Content-Type": "text/plain"},
                415,
            ),
        ):
            with self.subTest(method=method, status=status):
                response = self.client.request(
                    method, path, content=body, headers=supplied
                )
                self.assertEqual(response.status_code, status)
        self.assertEqual(self.store.items, before)
        self.assertEqual(self.upstream.calls, [])


def dict_or_pairs(value):
    return list(value.items()) if isinstance(value, dict) else value


class IdentityConfigurationTests(unittest.TestCase):
    def test_environment_opt_in_does_not_change_private_default(self):
        environment = {"WEB_ORIGIN": ORIGIN, "WEB_UPSTREAM": SETTINGS.upstream}
        with patch.dict(os.environ, environment, clear=True):
            self.assertIsNone(WebSettings.from_environment().edge_secret_file)
            os.environ["WEB_EDGE_SECRET_FILE"] = "/run/secrets/public_edge_key"
            self.assertEqual(
                WebSettings.from_environment().edge_secret_file,
                Path("/run/secrets/public_edge_key"),
            )

    def test_unsafe_secret_files_fail_before_serving(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = root / "key"
            secret.write_text(KEY)
            secret.chmod(0o600)
            link = root / "link"
            link.symlink_to(secret)
            hardlink = root / "hardlink"
            hardlink.hardlink_to(secret)
            for path in (link, hardlink, root):
                with (
                    self.subTest(path=path),
                    self.assertRaises((ValueError, OSError)),
                ):
                    create_app(
                        replace(SETTINGS, edge_secret_file=path),
                        FakeUpstream(),
                    )
            hardlink.unlink()
            secret.chmod(0o644)
            with self.assertRaises(ValueError):
                create_app(
                    replace(SETTINGS, edge_secret_file=secret), FakeUpstream()
                )
            secret.chmod(0o600)
            for value in ("z" * 64, "A" * 64, "a" * 63, "a" * 4096):
                secret.write_text(value)
                with (
                    self.subTest(value=value[:8]),
                    self.assertRaises(ValueError),
                ):
                    create_app(
                        replace(SETTINGS, edge_secret_file=secret),
                        FakeUpstream(),
                    )

    def test_private_mode_ignores_unverified_caller_identity(self):
        store, upstream = Sessions(), FakeUpstream()
        with ASGITestClient(create_app(SETTINGS, upstream, store)) as client:
            response = client.post(
                "/api/session",
                json={},
                headers={"Origin": ORIGIN, "X-Depositar-Subject": ALICE},
            )
            self.assertEqual(response.status_code, 200)
            token = response.json()["token"]
            self.assertIsNone(store.get(token).owner)
            # Without an entrance a browser could name any network.
            response = client.post(
                "/api/turn",
                json={"query": "氣候", "version": 0},
                headers={
                    "Origin": ORIGIN,
                    "Authorization": "Bearer " + token,
                    "X-Depositar-Client-Network": "203.0.113.0/24",
                },
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(
                upstream.clients, [store.client_key(store.get(token))]
            )
        self.assertEqual(upstream.networks, [None])
