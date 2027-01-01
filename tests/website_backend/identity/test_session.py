"""Check owner binding and expiry when a guest reads or resets a search."""

import copy

from tests.support.web_support import ALICE, BOB, ORIGIN, public_headers
from tests.trace.fixtures import NOTICE_VERSION

from .fixtures import PublicIdentityFixture


class PublicIdentityHTTPTests(PublicIdentityFixture):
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
        self.assertEqual(self.store.get(token, "guest:" + ALICE).version, 1)

    def test_a_saved_reply_expires_before_the_session(self):
        now = [0]
        self.store.clock = lambda: now[0]
        token = self.store.create("guest:" + ALICE)
        attempt = {"X-Search-Turn": "v2:0:" + "a" * 32}
        now[0] = 100
        result = self.turn(token, headers=attempt.items())
        self.assertEqual(200, result.status_code)
        headers = {
            **self.headers,
            "Authorization": "Bearer " + token,
            **attempt,
        }
        now[0] = 699
        before = self.client.get("/api/session", headers=headers)
        self.assertEqual(result.json(), before.json())
        now[0] = 700
        after = self.client.get("/api/session", headers=headers)
        self.assertEqual({"status": "committed", "version": 1}, after.json())
        self.assertIsNone(self.store.items[token].saved_reply)
        self.assertEqual(200, self.turn(token, version=1).status_code)

    def test_a_kept_reply_is_only_for_its_own_session(self):
        guest = "guest:" + ALICE
        token, other = (self.store.create(guest) for _ in range(2))
        sought = ("X-Search-Turn", "0:" + "a" * 32)
        reply = self.turn(token, headers=[sought])
        self.assertEqual(200, reply.status_code, reply.text)

        def look_up(token, subject=ALICE):
            return self.client.get(
                "/api/session",
                headers=[
                    *public_headers(subject=subject).items(),
                    ("Authorization", "Bearer " + token),
                    sought,
                ],
            )

        found = look_up(token)
        self.assertEqual(200, found.status_code, found.text)
        self.assertEqual(reply.json(), found.json())
        unknown = look_up(other)
        self.assertEqual((204, b""), (unknown.status_code, unknown.content))
        self.assertEqual(410, look_up(token, BOB).status_code)
        for _ in range(2):
            self.store.create(guest)
        self.assertEqual(410, look_up(token).status_code)

    def test_guest_identity_change_cannot_rebind_an_existing_session(self):
        original = self.client.post(
            "/api/session", json={}, headers=self.headers
        )
        self.assertEqual(original.status_code, 200)
        token = original.json()["token"]
        for identity, denied, deleted in (
            (public_headers(subject=BOB), 410, 200),
            (public_headers(kind="user"), 401, 401),
        ):
            headers = {**identity, "Authorization": "Bearer " + token}
            response = self.client.post(
                "/api/turn",
                json={"query": "氣候", "version": 0},
                headers=headers,
            )
            self.assertEqual(response.status_code, denied)
            self.assertEqual(
                self.client.delete(
                    "/api/session", headers=headers
                ).status_code,
                deleted,
            )
            self.assertIn(token, self.store.items)
        self.assertEqual(self.store.get(token, "guest:" + ALICE).version, 0)
        self.assertEqual(self.upstream.calls, [])

    def test_guest_capacity_and_reset_do_not_affect_other_guest(self):
        alice, bob = (
            public_headers(subject=subject) for subject in (ALICE, BOB)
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

    def test_a_visitor_who_reloads_ten_times_can_search_each_time(self):
        for _ in range(11):
            opened = self.client.post(
                "/api/session", json={}, headers=self.headers
            )
            self.assertEqual(200, opened.status_code, opened.text)
            token = opened.json()["token"]
            reply = self.client.post(
                "/api/turn",
                json={"query": "氣候", "version": 0},
                headers={**self.headers, "Authorization": "Bearer " + token},
            )
            self.assertEqual(200, reply.status_code, reply.text)
        self.assertEqual(2, len(self.store.items))

    def test_session_management_keeps_public_owner_and_search_state(self):
        identity = public_headers()
        created = self.client.post(
            "/api/session",
            json={"capture": True, "consent_version": NOTICE_VERSION},
            headers=identity,
        )
        self.assertEqual(created.status_code, 200)
        value = created.json()
        self.assertFalse(value["trace"]["enabled"])
        self.assertEqual("unavailable", value["trace"]["capture_status"])
        token = value["token"]
        session = self.store.get(token, "guest:" + ALICE)
        session.version = 3
        session.state.topic = "synthetic private topic"
        session.pending = "synthetic private refinement"
        before = copy.deepcopy(self.store.items)
        headers = {**identity, "Authorization": "Bearer " + token}
        read_headers = {
            name: value for name, value in headers.items() if name != "Origin"
        }
        read = self.client.get("/api/session", headers=read_headers)
        self.assertEqual(read.status_code, 200)
        self.assertEqual(set(read.json()), {"trace", "resume"})
        self.assertEqual([], read.json()["resume"]["searches"])
        self.assertFalse(read.json()["trace"]["enabled"])
        self.assertIsNone(read.json()["trace"]["shared_search_id"])
        self.assertEqual(read.json()["trace"]["capture_status"], "disabled")
        self.assertNotIn("synthetic private", read.text)
        withdrawn = self.client.request(
            "PATCH",
            "/api/session",
            json={"capture": False},
            headers=headers,
        )
        self.assertEqual(withdrawn.status_code, 200)
        self.assertEqual(withdrawn.json(), {"trace": read.json()["trace"]})
        for identity, status in (
            (public_headers(subject=BOB), 410),
            (public_headers(kind="user"), 401),
        ):
            other = {**identity, "Authorization": "Bearer " + token}
            for method in ("GET", "PATCH"):
                payload = (
                    {"json": {"capture": False}} if method == "PATCH" else {}
                )
                denied = self.client.request(
                    method, "/api/session", headers=other, **payload
                )
                self.assertEqual(denied.status_code, status)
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
