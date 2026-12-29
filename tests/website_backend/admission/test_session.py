"""Check session extension, reset and one-time help replies."""

from tests.support.web_support import ORIGIN

from .fixtures import AdmissionFixture


class WebAdmissionTests(AdmissionFixture):
    async def test_extension_uses_the_session_boundary_and_server_clock(self):
        token = self.store.create()
        session = self.store.get(token)
        session.advance_turn()
        self.store.clock = lambda: session.expires - 1
        headers = {"Origin": ORIGIN, "Authorization": "Bearer " + token}
        for invalid, status in (
            ({}, 403),
            ({"Origin": ORIGIN}, 401),
            ({**headers, "Authorization": "Bearer " + "a" * 43}, 410),
        ):
            response = await self.client.patch(
                "/api/session", json={"extensions": 0}, headers=invalid
            )
            self.assertEqual(status, response.status_code)
        for body in (
            {"extensions": True},
            {"extensions": 5},
            {"extensions": 0, "capture": False},
        ):
            response = await self.client.patch(
                "/api/session", json=body, headers=headers
            )
            self.assertEqual(422, response.status_code)
        self.assertEqual(0, session.extensions)
        now = session.expires - 1
        self.store.clock = lambda: now
        response = await self.client.patch(
            "/api/session", json={"extensions": 0}, headers=headers
        )
        self.assertEqual(200, response.status_code)
        extension = response.json()["extension"]
        self.assertEqual(1, extension["extensions"])
        self.assertAlmostEqual(1801, extension["expires_in"])
        self.assertEqual([], self.upstream.calls)

    async def test_distress_reply_is_read_once_by_the_sending_attempt(self):
        self.upstream.status, self.upstream.reason = "rejected", "distress"
        self.upstream.log_without_question = True
        for prefix in ("", "v2:"):
            with self.subTest(prefix=prefix):
                token = self.store.create()
                attempt = "0:" + "a" * 32
                reply = await self.turn(
                    token, **{"X-Search-Turn": prefix + attempt}
                )
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertTrue(reply.json()["result"]["search_anyway"])
                session = self.store.get(token)
                self.assertEqual(0, session.version)
                self.assertEqual((), session.history)
                self.assertNotIn("氣候", repr(session))
                self.assertIsNone(session.saved_reply)
                headers = {
                    "Origin": ORIGIN,
                    "Authorization": "Bearer " + token,
                }
                for lookup, expected in (
                    ("0:" + "b" * 32, 204),
                    (attempt, 200),
                    (attempt, 204),
                ):
                    recovered = await self.client.get(
                        "/api/session",
                        headers={**headers, "X-Search-Turn": lookup},
                    )
                    self.assertEqual(expected, recovered.status_code)
                    if expected == 200:
                        self.assertEqual(reply.json(), recovered.json())
                        self.assertNotIn("interaction", recovered.json())
                self.assertFalse(session.admitted_attempts)

    async def test_help_expires_without_retiring_the_previous_reply(self):
        now = 0
        self.store.clock = lambda: now
        token = self.store.create()
        prior = "a" * 32
        await self.turn(token, **{"X-Search-Turn": "0:" + prior})
        self.upstream.status, self.upstream.reason = "rejected", "distress"
        now = 1
        attempt = "b" * 32
        await self.turn(token, 1, **{"X-Search-Turn": "1:" + attempt})
        _, status, saved = await self.store.reconcile(token, None, 0, [prior])
        self.assertEqual("committed", status)
        self.assertIsNotNone(saved)
        now = self.store.get(token).help_expires
        _, status, saved = await self.store.reconcile(
            token, None, 1, [attempt]
        )
        self.assertEqual("not_admitted", status)
        self.assertIsNone(saved)

    async def test_reset_revokes_the_session_without_an_api_notification(self):
        token = self.store.create()
        self.assertEqual(200, (await self.turn(token)).status_code)

        response = await self.client.delete(
            "/api/session",
            headers={"Origin": ORIGIN, "Authorization": "Bearer " + token},
        )
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(410, (await self.turn(token)).status_code)
        self.assertEqual(1, len(self.upstream.calls))

    async def test_private_reset_revokes_a_running_search(self):
        token = self.store.create()
        started = self.store.begin(token, 0)
        self.assertTrue(started.busy)
        reply = await self.client.delete(
            "/api/session",
            headers={"Origin": ORIGIN, "Authorization": "Bearer " + token},
        )
        self.assertEqual(200, reply.status_code)
        self.assertNotIn(token, self.store.items)
