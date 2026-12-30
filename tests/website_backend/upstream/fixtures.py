"""Provide private API replies and a mock transport for website tests."""

import asyncio
import ssl
import unittest
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.website_backend.upstream import Upstream
from tests.support.dataset_fixtures import ConversationFixture
from tests.support.web_support import SETTINGS


@contextmanager
def mock_upstream(handler: Callable[[httpx.Request], httpx.Response]):
    """Answer what the website asks the API with this handler."""
    transport = httpx.MockTransport(handler)
    factory = httpx.AsyncClient
    with (
        patch(
            "depositarai.website_backend.upstream.read_secret",
            return_value="1" * 64,
        ),
        patch(
            "depositarai.website_backend.upstream.httpx.AsyncClient",
            side_effect=lambda **kwargs: factory(
                transport=transport, **kwargs
            ),
        ) as constructor,
    ):
        yield constructor


class TransportFixture(unittest.TestCase):
    def search_response(self):
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            ConversationFixture(),
        )
        response = asyncio.run(
            engine.turn(TurnRequest(query="氣候"), "website-transport-test")
        )
        self.assertEqual(response.status, "ok")
        self.assertTrue(response.search.cards)
        return response.model_dump()

    def invoke(
        self, handler: Callable[[httpx.Request], httpx.Response], payload=None
    ):
        with mock_upstream(handler) as constructor:
            value = asyncio.run(
                Upstream(SETTINGS).turn(payload or {"query": "氣候"})
            )
            self.assertFalse(constructor.call_args.kwargs["trust_env"])
            self.assertFalse(constructor.call_args.kwargs["follow_redirects"])
            context = constructor.call_args.kwargs["verify"]
            self.assertIsInstance(context, ssl.SSLContext)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertEqual(
                context.get_ca_certs(binary_form=True),
                httpx.create_ssl_context(trust_env=False).get_ca_certs(
                    binary_form=True
                ),
            )
            return value

    def resource_context(self, dataset_url: str):
        return [
            {
                "resource_id": "11111111-1111-4111-8111-111111111111",
                "name": "氣候資料.csv",
                "format": "CSV",
                "url": dataset_url
                + "/resource/11111111-1111-4111-8111-111111111111",
                "columns": ["觀測日期", "氣溫"],
                "matching_columns": [1],
                "excerpt": "",
            },
            {
                "resource_id": "22222222-2222-4222-8222-222222222222",
                "name": "氣候報告.pdf",
                "format": "PDF",
                "url": dataset_url
                + "/resource/22222222-2222-4222-8222-222222222222",
                "columns": [],
                "excerpt": "氣候觀測摘要。",
            },
        ]
