"""Check cache generations and revocation on reset and store failure."""

import json
from unittest import mock

import httpx
from redis.exceptions import OutOfMemoryError

from depositarai.website_backend.app import create_app
from depositarai.website_backend.redis_sessions import KEY_PREFIX
from depositarai.website_backend.session_limits import REDIS_MAX_MEMORY
from tests.support.session_cache_fixture import GenerationCacheFixture
from tests.support.web_support import ORIGIN, SETTINGS
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)


class SharedSessionsTests(SharedSessionsFixture):
    async def test_two_servers_use_the_shared_session_identity_and_expiry(
        self,
    ):
        token = await self.start(self.a)
        other = await self.start(self.b)
        self.assertEqual(200, (await self.turn(self.a, token, 0)).status_code)
        self.assertEqual(200, (await self.turn(self.b, other, 0)).status_code)
        self.assertEqual(200, (await self.turn(self.b, token, 1)).status_code)
        scope = self.upstream_a.score_sessions[0]
        self.assertNotEqual(scope.key, self.upstream_b.score_sessions[0].key)
        self.assertEqual(scope, self.upstream_b.score_sessions[1])
        clear = await self.b.delete("/api/session", headers=self.bearer(token))
        self.assertEqual(200, clear.status_code, clear.text)
        self.problem(await self.turn(self.a, token, 2), 410, "session_expired")

    async def test_reset_changes_cache_generation_for_both_apis(self):
        fixture = GenerationCacheFixture(self, self.store_a, self.store_b)
        await fixture.check_reset()

    async def test_reset_revokes_session_at_redis_memory_limit(self):
        token = await self.start(self.a)
        redis = self.store_a.redis
        block_size = 1024 * 1024
        # Allocate inside Redis so the write request itself stays small.
        fill = """
return redis.call('SET', KEYS[1], string.rep('x', ARGV[1]), 'EX', 60)
"""
        headers = self.bearer(token)
        keys = []
        try:
            with self.assertRaises(OutOfMemoryError):
                for block in range(REDIS_MAX_MEMORY // block_size + 1):
                    key = f"{KEY_PREFIX}test-memory:{block}"
                    await redis.eval(fill, 1, key, block_size)
                    keys.append(key)
            response = await self.b.delete("/api/session", headers=headers)
        finally:
            if keys:
                await redis.delete(*keys)
        self.assertEqual(response.status_code, 200, response.text)
        response = await self.a.get("/api/session", headers=headers)
        self.problem(response, 410, "session_expired")

    async def test_reset_revokes_session_when_generation_advance_fails(self):
        redis = self.store_a.redis
        live_index = KEY_PREFIX + "live"
        live_before = await redis.zcard(live_index)
        token = await self.start(self.a)
        invalid_generation = KEY_PREFIX + "test-invalid-generation"
        await redis.set(invalid_generation, "invalid", ex=60)
        self.addAsyncCleanup(redis.execute_command, "DEL", invalid_generation)

        headers = self.bearer(token)
        with mock.patch(
            "depositarai.website_backend.redis_sessions.CACHE_GENERATION",
            invalid_generation,
        ):
            response = await self.b.delete("/api/session", headers=headers)
        self.problem(response, 503, "session_store_unavailable")
        response = await self.a.get("/api/session", headers=headers)
        self.problem(response, 410, "session_expired")
        self.assertEqual(await redis.zcard(live_index), live_before)

    async def test_late_cache_write_stays_in_the_retired_generation(self):
        fixture = GenerationCacheFixture(self, self.store_a, self.store_b)
        await fixture.check_late_write()

    async def test_unknown_schema_and_store_failure_never_fall_back_to_ram(
        self,
    ):
        token = await self.start(self.a)
        key = self.store_a._key(token)
        raw = await self.store_a.redis.get(key)
        self.assertNotIn(token.encode(), raw)
        value = json.loads(raw)
        value["schema_version"] += 1
        await self.store_a.redis.set(key, json.dumps(value), keepttl=True)
        self.problem(await self.turn(self.b, token, 0), 410, "session_expired")
        self.assertEqual(self.upstream_b.calls, [])

        denied = self.backend(password="0" * 64)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=create_app(SETTINGS, self.upstream_b, denied)
            ),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN},
        )
        async with client as failed:
            self.problem(
                await self.turn(failed, token, 0),
                503,
                "session_store_unavailable",
            )
            self.problem(
                await failed.post("/api/session", json={}),
                503,
                "session_store_unavailable",
            )
        self.assertEqual(self.upstream_b.calls, [])
        cleared = await self.b.delete(
            "/api/session", headers=self.bearer(token)
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertIsNone(await self.store_a.redis.get(key))
