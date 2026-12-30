"""Check private endpoints, eligibility and malformed HTTP replies."""

import asyncio
from unittest.mock import patch

import httpx

from depositarai.api.conversation.app import _turn_response_data
from depositarai.api.conversation.wire.older_websites import (
    TURN_CONTRACT_HEADER,
)
from depositarai.api.conversation.wire.turn_replies import (
    MAX_TURN_RESPONSE_BYTES,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.website_backend import upstream as api
from depositarai.website_backend.session_status import _can_replay
from depositarai.website_backend.sessions import SavedReply
from depositarai.website_backend.upstream import Upstream, UpstreamError
from tests.support.dataset_fixtures import IDS
from tests.support.web_support import SETTINGS, plain_search

from .fixtures import TransportFixture


class TransportTests(TransportFixture):
    def test_count_recovery_requires_the_original_catalog_and_withdrawals(
        self,
    ):
        current = ["b" * 64, "c" * 64]

        def handle(request: httpx.Request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/v1/version")
            return httpx.Response(
                200,
                json={
                    "catalog_manifest_sha256": current[0],
                    "eligibility": {"sha256": current[1]},
                },
            )

        upstream = Upstream(SETTINGS)
        saved = SavedReply(
            revision="b" * 40,
            result={"catalog_count": True},
            context_used={},
        )
        factory = httpx.AsyncClient
        with (
            patch(
                "depositarai.website_backend.upstream.read_secret",
                return_value="1" * 64,
            ),
            patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=httpx.MockTransport(handle), **kwargs
                ),
            ),
        ):
            self.assertFalse(asyncio.run(_can_replay(saved, upstream)))
            saved.count_snapshot = tuple(current)
            self.assertTrue(asyncio.run(_can_replay(saved, upstream)))
            for index in (0, 1):
                original = current[index]
                current[index] = "d" * 64
                self.assertFalse(asyncio.run(_can_replay(saved, upstream)))
                current[index] = original

    def test_fixed_endpoint_credential_and_schema(self):
        def handler(request: httpx.Request):
            self.assertEqual(
                str(request.url), "http://conversation-api:8000/v1/turn"
            )
            self.assertEqual(
                request.headers["authorization"], "Bearer " + "1" * 64
            )
            return httpx.Response(
                200,
                json=TurnResponse(
                    status="rejected",
                    message="不支援",
                    state=SearchState(),
                    revision="a" * 40,
                ).model_dump(),
            )

        self.assertEqual(self.invoke(handler).status, "rejected")

    def test_neighbouring_servers_preserve_log_suppression(self):
        old = {
            "status": "degraded",
            "message": "Example",
            "state": {},
            "revision": "a" * 40,
            "private": True,
            "search": {
                **plain_search().model_dump(),
                "api_version": "1-draft",
            },
        }

        def old_api(request: httpx.Request):
            self.assertIn(TURN_CONTRACT_HEADER, request.headers)
            return httpx.Response(200, json=old)

        result = self.invoke(old_api)
        self.assertTrue(result.log_without_question)
        self.assertIs(result.model_dump()["log_without_question"], True)
        self.assertEqual(result.search.api_version, "1")
        self.assertNotIn("private", result.model_dump())
        for flag in (True, False):
            with self.assertRaises(ValueError):
                TurnResponse.model_validate(
                    {**old, "log_without_question": flag}
                )

        headers = {"X-Depositar-Overview-Publishers": "1"}
        reply = _turn_response_data(result, result.model_dump(), headers)
        self.assertTrue(reply["private"])
        self.assertNotIn("log_without_question", reply)
        self.assertEqual(reply["search"]["api_version"], "1-draft")
        headers[TURN_CONTRACT_HEADER] = "34"
        self.assertEqual(
            _turn_response_data(result, result.model_dump(), headers),
            result.model_dump(),
        )

    def test_redirect_never_followed(self):
        calls = []

        def handler(request: httpx.Request):
            calls.append(request)
            return httpx.Response(
                307, headers={"Location": "https://evil.test"}
            )

        with self.assertRaises(UpstreamError):
            self.invoke(handler)
        self.assertEqual(len(calls), 1)

    def test_oversized_reply_finishes_reader_before_closing_response(self):
        closed_at_cleanup = []

        class OversizedReply(httpx.Response):
            async def aiter_bytes(self, chunk_size: int | None = None):
                try:
                    yield b"x" * (api.MAX_TURN_DOWNLOAD_BYTES + 1)
                finally:
                    closed_at_cleanup.append(self.is_closed)

        with self.assertRaises(UpstreamError):
            self.invoke(
                lambda request: OversizedReply(
                    200, stream=httpx.ByteStream(b"")
                )
            )
        self.assertEqual([False], closed_at_cleanup)

    def test_oversized_or_malformed_response(self):
        for content in (
            b"x" * (MAX_TURN_RESPONSE_BYTES + 1),
            b"not json",
            b'{"status":"ok","status":"rejected"}',
        ):
            with (
                self.subTest(size=len(content)),
                self.assertRaises(UpstreamError),
            ):
                self.invoke(
                    lambda _request: httpx.Response(200, content=content)
                )

    def test_timeout_is_sanitized(self):
        def handler(_request: httpx.Request):
            raise httpx.ReadTimeout("internal secret")

        with self.assertRaises(UpstreamError) as caught:
            self.invoke(handler)
        self.assertNotIn("secret", str(caught.exception))

    def test_busy_and_inconsistent_status(self):
        with self.assertRaises(UpstreamError) as caught:
            self.invoke(lambda _request: httpx.Response(429))
        self.assertEqual(caught.exception.status, 429)
        with self.assertRaises(UpstreamError) as caught:
            self.invoke(lambda _request: httpx.Response(422))
        self.assertEqual(caught.exception.status, 503)
        value = TurnResponse(
            status="unavailable",
            message="暫停",
            state=SearchState(),
            revision="a" * 40,
        ).model_dump()
        with self.assertRaises(UpstreamError):
            self.invoke(lambda _request: httpx.Response(200, json=value))

    def test_eligibility_reply_at_the_byte_limit(self):
        body = b'{"status":"eligible"}'.ljust(256)
        factory = httpx.AsyncClient
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, content=body)
        )
        with (
            patch(
                "depositarai.website_backend.upstream.read_secret",
                return_value="1" * 64,
            ),
            patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **options: factory(
                    transport=transport, **options
                ),
            ),
        ):
            self.assertTrue(asyncio.run(Upstream(SETTINGS).eligible(IDS[:1])))
