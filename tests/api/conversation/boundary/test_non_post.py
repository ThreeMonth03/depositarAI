"""Check which requests may carry a body outside POST."""

import asyncio
from unittest.mock import patch

from depositarai.http_server.body import bounded_body
from tests.api.conversation.fixtures.boundary import ASGICase


class ConversationASGITests(ASGICase):
    async def test_non_post_methods_accept_only_an_empty_body(self):
        for method, expected in (("GET", 200), ("HEAD", 405), ("DELETE", 405)):
            consumed = False

            # The last wait ends only when the server cancels it.
            async def receive():  # noqa: RET503
                nonlocal consumed
                if not consumed:
                    consumed = True
                    return {
                        "type": "http.request",
                        "body": b"",
                        "more_body": False,
                    }
                await asyncio.Future()

            with self.subTest(method=method):
                result = await self.exchange(
                    self.scope(
                        method=method,
                        path="/healthz",
                        headers=[(b"content-length", b"0")],
                    ),
                    receive,
                )
                self.assertEqual(self.response(result)[0], expected)
        self.assertFalse(self.backend.calls)

    async def test_non_post_declared_bodies_are_rejected_without_reading(self):
        async def unread():
            self.fail("A non-POST request declared an unsupported body")

        for method in ("GET", "HEAD", "DELETE"):
            for headers in (
                [(b"content-length", b"16384")],
                [(b"content-length", b"-1")],
                [(b"transfer-encoding", b"chunked")],
            ):
                with self.subTest(method=method, headers=headers):
                    result = await self.exchange(
                        self.scope(
                            method=method, path="/healthz", headers=headers
                        ),
                        unread,
                    )
                    self.assertEqual(self.response(result)[0], 400)
        self.assertFalse(self.backend.calls)

    async def test_non_post_stream_rejects_missing_or_zero_length(
        self,
    ):
        async def receive():
            return {"type": "http.request", "body": b"x", "more_body": True}

        for method in ("GET", "HEAD", "DELETE"):
            for headers in ([], [(b"content-length", b"0")]):
                with self.subTest(method=method, headers=headers):
                    result = await self.exchange(
                        self.scope(
                            method=method, path="/healthz", headers=headers
                        ),
                        receive,
                    )
                    self.assertEqual(self.response(result)[0], 400)
        self.assertFalse(self.backend.calls)

    async def test_non_post_body_deadline_cancels_the_pending_receive(self):
        for method in ("GET", "HEAD", "DELETE"):
            cancelled = asyncio.Event()

            async def receive():
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

            async def shortened_read(receive, *, limit, timeout=5):
                self.assertEqual(limit, 0)
                self.assertEqual(timeout, 5)
                return await bounded_body(receive, limit=limit, timeout=0.01)

            with (
                self.subTest(method=method),
                patch(
                    "depositarai.http_server.body.bounded_body", shortened_read
                ),
            ):
                result = await self.exchange(
                    self.scope(method=method, path="/healthz", headers=[]),
                    receive,
                )
                self.assertEqual(self.response(result)[0], 408)
                self.assertTrue(cancelled.is_set())
        self.assertFalse(self.backend.calls)
