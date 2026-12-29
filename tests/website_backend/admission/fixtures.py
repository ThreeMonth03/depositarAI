"""Provide a website and an asynchronous client for admission tests."""

import unittest
from typing import Any

import httpx

from depositarai.http_server.application import Application
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream


class AdmissionFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store, self.upstream = Sessions(), FakeUpstream()
        self.client = self.website(
            create_app(SETTINGS, self.upstream, self.store)
        )

    def website(self, app: Application):
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )
        self.addAsyncCleanup(client.aclose)
        return client

    async def turn(
        self,
        token: str,
        version: int = 0,
        client: httpx.AsyncClient | None = None,
        **headers: Any,
    ):
        return await (client or self.client).post(
            "/api/turn",
            json={"query": "氣候", "version": version},
            headers={
                "Origin": ORIGIN,
                "Authorization": "Bearer " + token,
                **headers,
            },
        )
