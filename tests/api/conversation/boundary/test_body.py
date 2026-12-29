"""Check the size, declared length and deadline of a streamed body."""

import asyncio
from unittest.mock import patch

from depositarai.http_server.body import bounded_body
from tests.api.conversation.fixtures.boundary import ASGICase


class ConversationASGITests(ASGICase):
    async def test_missing_and_invalid_content_lengths_fail_before_body_read(
        self,
    ):
        async def unread():
            self.fail("Body read with an invalid declared length")

        headers = self.scope()["headers"][:2]
        for value in (None, b"", b"-1", b"+2", b"1.0", b"999999999", b"\xff"):
            with self.subTest(value=value):
                request_headers = headers + (
                    [] if value is None else [(b"content-length", value)]
                )
                result = await self.exchange(
                    self.scope(headers=request_headers), unread
                )
                self.assertEqual(self.response(result)[0], 411)
        self.assertFalse(self.backend.calls)

    async def test_streamed_body_is_bounded_even_when_declared_size_is_small(
        self,
    ):
        chunks = iter(
            [
                {
                    "type": "http.request",
                    "body": b"x" * 8192,
                    "more_body": True,
                },
                {
                    "type": "http.request",
                    "body": b"x" * 8193,
                    "more_body": True,
                },
            ]
        )

        async def receive():
            return next(chunks)

        result = await self.exchange(self.scope(), receive)
        self.assertEqual(self.response(result)[0], 400)
        self.assertFalse(self.backend.calls)

    async def test_body_deadline_cancels_the_pending_receive(self):
        cancelled = asyncio.Event()

        async def receive():
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        async def shortened_read(receive, *, limit, timeout=5):
            self.assertEqual(timeout, 5)
            return await bounded_body(receive, limit=limit, timeout=0.01)

        with patch(
            "depositarai.http_server.body.bounded_body", shortened_read
        ):
            result = await self.exchange(self.scope(), receive)
        self.assertEqual(self.response(result)[0], 408)
        self.assertTrue(cancelled.is_set())
        self.assertFalse(self.backend.calls)
