"""Check the admission headers and retry hints on private calls."""

import time
from collections.abc import Callable
from unittest.mock import patch

import httpx

from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.website_backend.boundary import problem
from depositarai.website_backend.upstream import Upstream, UpstreamError
from tests.support.web_support import SETTINGS

from .fixtures import AdmissionFixture


class WebAdmissionTests(AdmissionFixture):
    async def upstream_turn(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        client: str,
        network: str | None = None,
        session: ScoreCacheSessionKey | None = None,
    ):
        factory = httpx.AsyncClient
        with (
            patch(
                "depositarai.website_backend.upstream.read_secret",
                return_value="1" * 64,
            ),
            patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=httpx.MockTransport(handler), **kwargs
                ),
            ),
        ):
            return await Upstream(SETTINGS).turn(
                {"query": "氣候"}, client, network, session
            )

    async def test_upstream_sends_the_key_and_keeps_a_bounded_hint(self):
        for value, expected in (
            ("7", 7),
            ("99", 99),
            (None, 2),
            ("0", 2),
            ("100", 2),
            ("1.5", 2),
            ("Wed, 21 Oct 2030 07:28:00 GMT", 2),
        ):
            seen = []

            def handler(request: httpx.Request):
                seen.append(request.headers.get("x-depositar-client"))
                headers = {} if value is None else {"Retry-After": value}
                return httpx.Response(429, headers=headers)

            with (
                self.subTest(value=value),
                self.assertRaises(UpstreamError) as caught,
            ):
                await self.upstream_turn(handler, "c" * 64)
            self.assertEqual(429, caught.exception.status)
            self.assertEqual(expected, caught.exception.retry_after)
            self.assertEqual(["c" * 64], seen)
        seen = []

        def unkeyed(request: httpx.Request):
            seen.append(request.headers.get("x-depositar-client"))
            return httpx.Response(429)

        with self.assertRaises(UpstreamError):
            await self.upstream_turn(unkeyed, None)
        self.assertEqual([None], seen)

    async def test_upstream_sends_the_network_key_beside_the_client_key(self):
        seen = []
        session = ScoreCacheSessionKey(
            "e" * 64, int(time.time() * 1000) + 60_000
        )

        def handler(request: httpx.Request):
            seen.append(
                (
                    request.headers.get("x-depositar-client"),
                    request.headers.get("x-depositar-client-network"),
                    request.headers.get("x-depositar-session"),
                    request.headers.get("x-depositar-session-expiry"),
                    request.headers["authorization"],
                )
            )
            return httpx.Response(429)

        for network in ("d" * 64, None):
            with self.assertRaises(UpstreamError):
                await self.upstream_turn(handler, "c" * 64, network, session)
        self.assertEqual(
            [
                (
                    "c" * 64,
                    network,
                    session.key,
                    str(session.expires_at_ms),
                    "Bearer " + "1" * 64,
                )
                for network in ("d" * 64, None)
            ],
            seen,
        )


def test_only_temporary_problems_have_a_retry_hint():
    assert problem(429, "session_capacity").headers["Retry-After"] == "2"
    assert problem(503, "unavailable").headers["Retry-After"] == "2"
    assert "Retry-After" not in problem(400, "invalid_request").headers
    assert "Retry-After" not in problem(409, "session_changed").headers
    assert "Retry-After" not in problem(410, "session_expired").headers
