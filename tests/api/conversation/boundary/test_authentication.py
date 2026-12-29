"""Check the key and repeated headers before anything reads the body."""

import json

from tests.api.conversation.fixtures.boundary import ASGICase, BoundaryCase
from tests.support.dataset_fixtures import KEY


class ConversationBoundaryTests(BoundaryCase):
    def test_authentication_and_duplicate_headers_precede_backend(self):
        for authorization in ("", "Bearer wrong", "Basic " + KEY):
            response = self.client.post(
                "/v1/turn",
                json={"query": "氣候"},
                headers={"Authorization": authorization},
            )
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
        response = self.client.post(
            "/v1/turn",
            json={"query": "氣候"},
            headers=[("Authorization", "Bearer " + KEY)] * 2,
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.fixture.backend.calls)


class ConversationASGITests(ASGICase):
    async def test_auth_and_duplicate_headers_reject_before_body(
        self,
    ):
        async def unread():
            self.fail(
                "Body read before rejecting authentication or "
                "ambiguous headers"
            )

        for headers, status in (
            ([(b"content-type", b"text/plain")], 401),
            ([(b"authorization", b"wrong")] * 2, 400),
            (self.scope()["headers"] + [(b"Content-Length", b"999")], 400),
            (
                self.scope()["headers"]
                + [(b"x-depositar-remaining-ms", b"50")] * 2,
                400,
            ),
            (
                self.scope()["headers"] + [(b"Content-Type", b"text/plain")],
                400,
            ),
        ):
            with self.subTest(headers=headers):
                result = await self.exchange(
                    self.scope(headers=headers), unread
                )
                code, response_headers, payload = self.response(result)
                self.assertEqual(code, status)
                self.assertEqual(
                    response_headers[b"cache-control"], b"no-store"
                )
                self.assertNotIn(KEY, json.dumps(payload))
        self.assertFalse(self.backend.calls)

        for method in ("GET", "HEAD", "DELETE"):
            result = await self.exchange(
                self.scope(
                    method=method,
                    path="/v1/version",
                    headers=[(b"content-length", b"1")],
                ),
                unread,
            )
            self.assertEqual(self.response(result)[0], 401)
