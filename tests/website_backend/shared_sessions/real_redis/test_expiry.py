"""Check Redis expiry, extension and capacity across workers."""

import asyncio
from unittest import mock

from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.schemas import Feedback
from depositarai.website_backend.sessions import SessionError
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)


class SharedSessionsTests(SharedSessionsFixture):
    async def test_extension_is_read_only_above_half_capacity(self):
        store = self.backend(capacity=4)
        token = await self.open_owned(store)
        key, redis = store._key(token), store.redis
        async with store.turn(token, 0, "owner:a") as active:
            active.advance_turn()
        async with store.turn(token, 1, "owner:a", attempt="a" * 32):
            pass
        await store.save_feedback(token, active, Feedback(1, None, "helpful"))
        second = await self.open_owned(store, owner="owner:b")
        third = await self.open_owned(store, owner="owner:c")
        indexes = list(store._indexes(active))
        deadline = active.expires_at_ms - (store.ttl - 60) * 1000
        for suffix in ("", ":cache-generation", ":feedback", ":attempts"):
            await redis.pexpireat(key + suffix, deadline)
        for index in indexes:
            await redis.zadd(index, {key: deadline})

        async def snapshot():
            return await redis.eval(
                """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local values = {}
local function expiry(key)
    local left = redis.call('PTTL', key)
    return left < 0 and left or ms + left
end
for i, key in ipairs(KEYS) do
    values[i] = {redis.call('GET', key), expiry(key)}
end
for i = 1, #ARGV do
    local index = ARGV[i]
    values[#values + 1] = {
        redis.call('ZSCORE', index, KEYS[1]),
        redis.call('ZCARD', index), expiry(index)
    }
end
return values
""",
                5,
                key,
                key + ":cache-generation",
                key + ":turn",
                key + ":attempts",
                key + ":feedback",
                *indexes,
            )

        before = await snapshot()
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await store.extend(token, "owner:a", 0)
        self.assertEqual(before, await snapshot())
        await redis.zadd(indexes[0], {store._key(third): 1})
        result = await store.extend(token, "owner:a", 0)
        self.assertEqual(1, result.extensions)
        self.assertEqual(3, await redis.zcard(indexes[0]))
        self.assertIsNotNone(await store.read(second, "owner:b"))

    async def test_two_workers_extend_only_the_live_search_and_its_fences(
        self,
    ):
        store = self.store_a
        token, session = await store.open("owner", network="network")
        self.addAsyncCleanup(store.clear, token, "owner", bool)
        key, redis = store._key(token), store.redis
        async with store.turn(token, 0, "owner") as active:
            active.advance_turn()
            active.state = SearchState(topic="水質")
            active.remember_search()
        async with store.turn(token, 1, "owner", attempt="a" * 32):
            pass
        await store.save_feedback(token, session, Feedback(1, None, "helpful"))
        old = session.expires_at_ms
        deadline = old - (store.ttl - 60) * 1000
        indexes = store._indexes(session)
        for suffix in ("", ":cache-generation", ":feedback", ":attempts"):
            await redis.pexpireat(key + suffix, deadline)
        for index in indexes:
            await redis.zadd(index, {key: deadline})
        reply = key + ":reply:help"
        await redis.set(reply, "reply", pxat=deadline)
        extended = await asyncio.gather(
            store.extend(token, "owner", 0),
            self.store_b.extend(token, "owner", 0),
        )
        for result in extended:
            self.assertEqual(1, result.extensions)
            self.assertEqual(old + 60000, result.expires_at_ms)
        count = key + ":extensions"
        self.assertEqual(b"1", await redis.get(count))
        self.assertAlmostEqual(
            await redis.pttl(key), await redis.pttl(count), delta=1000
        )
        for index in indexes:
            self.assertEqual(old + 60000, await redis.zscore(index, key))
            self.assertGreater(await redis.pttl(index), 1800000)
        self.assertLessEqual(await redis.pttl(reply), 60000)
        for suffix in ("", ":cache-generation", ":feedback", ":attempts"):
            self.assertGreater(await redis.pttl(key + suffix), 1800000)
        await store.clear(token, "owner", bool)
        self.assertIsNone(await redis.get(count))
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await self.store_b.extend(token, "owner", 0)

    async def test_reload_with_skewed_website_clock(self):
        token = await self.start(self.a)
        reply = await self.turn(self.a, token, 0)
        self.assertEqual(200, reply.status_code)
        expiry = self.upstream_a.score_sessions[0].expires_at_ms
        for offset in (-3600, 3600):
            with (
                self.subTest(offset=offset),
                mock.patch("time.time", return_value=expiry / 1000 + offset),
            ):
                response = await self.b.get(
                    "/api/session", headers=self.bearer(token)
                )
                self.assertEqual(200, response.status_code)
                resume = response.json()["resume"]
                self.assertEqual(1, resume["version"])
                self.assertGreater(resume["expires_in"], 0)
                self.assertLessEqual(resume["expires_in"], self.store_b.ttl)
                session = await self.store_b.read(token, None)
                self.assertEqual(expiry, session.expires_at_ms)

    async def test_record_without_expiry_cannot_resume_or_run(self):
        token = await self.start(self.a)
        self.assertEqual(200, (await self.turn(self.a, token, 0)).status_code)
        key = self.store_a._key(token)
        redis = self.store_a.redis
        await redis.set(key, await redis.get(key))
        self.assertEqual(-1, await redis.pttl(key))
        response = await self.b.get("/api/session", headers=self.bearer(token))
        self.problem(response, 410, "session_expired")
        self.problem(await self.turn(self.b, token, 1), 410, "session_expired")
        self.assertEqual([], self.upstream_b.calls)

    async def test_expiry_does_not_slide_and_releases_all_capacity(self):
        a, b = [
            self.backend(
                ttl=1, capacity=1, owner_capacity=1, network_capacity=1
            )
            for _ in range(2)
        ]
        token, _ = await a.open("owner:a", network="example", capture=False)
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await b.read(token, "owner:b")
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await b.open("owner:b", network=None, capture=False)
        await asyncio.sleep(0.55)
        await b.read(token, "owner:a")
        await asyncio.sleep(0.65)
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await b.read(token, "owner:a")
        next_token, _ = await b.open(
            "owner:a", network="example", capture=False
        )
        await a.clear(next_token, "owner:a", bool)
