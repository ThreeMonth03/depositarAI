"""Deterministic conversation APIs for session cache and admission checks."""

import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from depositarai.api.conversation.app import create_app
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.website_backend.upstream import Upstream
from tests.support.dataset_fixtures import (
    KEY,
    ConversationFixture,
    ranked_with_digests,
)

OPS = ("conversation_translate", "rerank")
SETTINGS = Settings(
    "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True
)


class CacheBackend(ConversationFixture):
    def __init__(self):
        super().__init__()
        self.translation = {"topic_zh": "環境觀測"}
        self.pause_on = None
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def call(self, operation, payload, timeout):
        if operation == "conversation_plan":
            topic = json.loads(payload["message"])["message"]
            self.plan = {"kind": "new_search", "topic": topic}
        result = await super().call(operation, payload, timeout)
        if operation == self.pause_on:
            self.entered.set()
            await self.release.wait()
        if operation == "rerank":
            return ranked_with_digests([2.0] * len(payload["passages"]))
        return result

    def count(self, operation):
        return sum(name == operation for name, _, _ in self.calls)


def cache_api():
    return ConversationEngine(SETTINGS, CacheBackend())


async def open_session(store, identity):
    # Keep the fixture identity stable across allocations to test the
    # generation independently of the random session identity.
    with patch(
        "depositarai.website_backend.sessions.secrets.token_hex",
        return_value=identity,
    ):
        token, _ = await store.open(None)
    async with store.turn(token, 0, None) as session:
        return token, store.score_session(session)


async def cache_turn(api, scope, topic="coral reef"):
    return await api.turn(
        TurnRequest(query=topic), "cache-fixture", scope.key, session=scope
    )


class FixtureAPI:
    def __init__(self, test, settings):
        self.backend = CacheBackend()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=create_app(settings, self.backend)
            ),
            base_url="http://api.example.test",
            headers={"Authorization": "Bearer " + KEY},
        )
        test.addAsyncCleanup(self.client.aclose)

    async def turn(self, scope):
        response = await self.client.post(
            "/v1/turn",
            headers=Upstream._score_headers(scope),
            json={"query": "coral reef"},
        )
        response.raise_for_status()
        return TurnResponse.model_validate(response.json())


class GenerationCacheFixture:
    def __init__(self, test, store, peer):
        self.test, self.store, self.peer = test, store, peer
        temp = tempfile.TemporaryDirectory()
        test.addCleanup(temp.cleanup)
        key_file = Path(temp.name) / "key"
        key_file.write_text(KEY + "\n")
        key_file.chmod(0o600)
        settings = replace(SETTINGS, key_file=key_file)
        self.apis = FixtureAPI(test, settings), FixtureAPI(test, settings)

    async def start(self):
        token, scope = await open_session(self.store, "a" * 32)
        self.test.addAsyncCleanup(self.peer.clear, token, None, bool)
        return token, scope

    async def reset(self, token):
        self.test.assertTrue(await self.peer.clear(token, None, bool))
        return (await self.start())[1]

    async def check_turn(self, api, scope, *, cached=False):
        before = [api.backend.count(op) for op in OPS]
        result = await api.turn(scope)
        self.test.assertEqual("ok", result.status)
        self.test.assertEqual("applied", result.search.rerank_status)
        self.test.assertEqual(
            [int(not cached)] * len(OPS),
            [api.backend.count(op) - n for op, n in zip(OPS, before)],
        )
        return result.search.cards

    async def check_reset(self):
        token, scope = await self.start()
        first = [await self.check_turn(api, scope) for api in self.apis]
        other, other_scope = await open_session(self.peer, "b" * 32)
        self.test.addAsyncCleanup(self.peer.clear, other, None, bool)
        await self.check_turn(self.apis[0], other_scope)
        current = await self.reset(token)
        self.test.assertNotEqual(scope.key, current.key)
        second = [await self.check_turn(api, current) for api in self.apis]
        self.test.assertEqual(first, second)
        async with self.store.turn(other, 0, None) as session:
            other_scope = self.store.score_session(session)
        await self.check_turn(self.apis[0], other_scope, cached=True)

    async def check_late_write(self):
        token, scope = await self.start()
        api, peer_api = self.apis
        api.backend.pause_on = "conversation_translate"
        pending = asyncio.create_task(api.turn(scope))
        try:
            await asyncio.wait_for(api.backend.entered.wait(), 5)
            current = await self.reset(token)
            await self.check_turn(peer_api, current)
        finally:
            api.backend.release.set()
            result = await asyncio.wait_for(pending, 5)
        self.test.assertEqual("ok", result.status)
        await self.check_turn(api, current)
