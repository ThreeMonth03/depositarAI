"""Prepare an HTTP client, raw ASGI requests and an admission queue."""

import asyncio
import json
import tempfile
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

import httpx

from depositarai.api.conversation import app as conversation_app
from depositarai.api.conversation.app import create_app
from depositarai.api.shared.admission import FairQueue
from depositarai.api.shared.config import Settings
from depositarai.api.shared.readiness import BackendReadiness
from tests.support.dataset_fixtures import (
    IDS,
    KEY,
    ConversationFixture,
    ConversationHTTPFixture,
)
from tests.support.private_files import private_text


class BoundaryCase(unittest.TestCase):
    def setUp(self):
        self.fixture = ConversationHTTPFixture(self)
        self.client = self.fixture.client
        self.headers = self.fixture.headers


class ASGICase(unittest.IsolatedAsyncioTestCase):
    """Exercise raw ASGI headers, streaming bodies and Django disconnects."""

    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = private_text(Path(temporary.name) / "key", KEY + "\n")
        self.settings = Settings("a" * 40, "b" * 64, Path("/catalog"), key)
        self.backend = ConversationFixture()
        self.app = create_app(self.settings, self.backend)
        self.body = b'{"query":"climate"}'

    def scope(self, *, headers=None, method="POST", path="/v1/turn"):
        return {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers
            if headers is not None
            else [
                (b"authorization", ("Bearer " + KEY).encode()),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(self.body)).encode()),
            ],
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
        }

    def receiver(self, disconnect):
        """Give the body once, then nothing until the client goes away."""
        consumed = False

        async def receive():
            nonlocal consumed
            if not consumed:
                consumed = True
                return {
                    "type": "http.request",
                    "body": self.body,
                    "more_body": False,
                }
            await disconnect.wait()
            return {"type": "http.disconnect"}

        return receive

    async def exchange(self, scope, receive):
        messages = []

        async def send(message):
            messages.append(message)

        await self.app(scope, receive, send)
        return messages

    def response(self, messages):
        start = next(m for m in messages if m["type"] == "http.response.start")
        body = b"".join(
            m.get("body", b"")
            for m in messages
            if m["type"] == "http.response.body"
        )
        return (
            start["status"],
            {key.lower(): value for key, value in start["headers"]},
            json.loads(body),
        )

    @staticmethod
    def collect(messages):
        async def send(message):
            messages.append(message)

        return send

    async def cancel_task(self, task):
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


class AdmissionCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = private_text(Path(temporary.name) / "key", KEY + "\n")
        self.settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), key, True, 20
        )
        self.backend = ConversationFixture()
        self.tick, self.hold, self.started = 0, None, []
        original_call = self.backend.call

        async def controlled(operation, payload, timeout):
            # It starts together with "scope".
            if operation != "conversation_second_opinion":
                self.started.append(operation)
            second_opinion = operation == "scope" and "message" in payload
            if operation == self.hold and not second_opinion:
                self.entered.set()
                try:
                    await self.release.wait()
                finally:
                    self.cleaned.set()
            return await original_call(operation, payload, timeout)

        self.backend.call = controlled

        def readiness(backend, **kwargs):
            return BackendReadiness(backend, clock=lambda: self.tick, **kwargs)

        def line(*args, **kwargs):
            self.line = FairQueue(*args, **kwargs)
            return self.line

        with (
            patch.object(
                conversation_app, "BackendReadiness", side_effect=readiness
            ),
            patch.object(conversation_app, "FairQueue", side_effect=line),
        ):
            app = conversation_app.create_app(self.settings, self.backend)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer " + KEY},
        )
        self.addAsyncCleanup(self.client.aclose)

    async def turn(self, client=None, network=None):
        keys = {"X-Depositar-Client": client}
        keys["X-Depositar-Client-Network"] = network
        return await self.client.post(
            "/v1/turn",
            json={"query": "找氣候資料"},
            headers={k: v for k, v in keys.items() if v is not None},
        )

    async def overview(self, client: httpx.AsyncClient | None = None):
        return await (client or self.client).post(
            "/v1/overview",
            json={
                "query": "找氣候資料",
                "catalog_manifest_sha256": "b" * 64,
                "dataset_ids": [IDS[0], IDS[1]],
            },
        )

    def assert_plain(self, response):
        """A turn the line cannot take is answered by a plain search."""
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "degraded")
        self.assertIsNone(response.json()["plan"])

    def queued(self, client, network=None):
        task = asyncio.create_task(self.turn(client, network))
        self.addAsyncCleanup(self.stop_owner, task)
        return task

    async def waiting(self, count):
        async with asyncio.timeout(2):
            while (
                len(self.line._line)
                + len(self.line._private)
                + len(self.line._first)
                != count
            ):
                await asyncio.sleep(0.001)

    async def stop_owner(self, task):
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def hold_owner(self, operation):
        self.hold = operation
        self.entered, self.release, self.cleaned = (
            asyncio.Event(),
            asyncio.Event(),
            asyncio.Event(),
        )
        self.started.clear()
        task = asyncio.create_task(
            self.client.get("/readyz") if operation == "ready" else self.turn()
        )
        self.addAsyncCleanup(self.stop_owner, task)
        entered = asyncio.create_task(self.entered.wait())
        self.addAsyncCleanup(self.stop_owner, entered)
        async with asyncio.timeout(20):
            await asyncio.wait(
                {task, entered}, return_when=asyncio.FIRST_COMPLETED
            )
        self.assertTrue(self.entered.is_set(), f"owner missed {operation}")
        return task
