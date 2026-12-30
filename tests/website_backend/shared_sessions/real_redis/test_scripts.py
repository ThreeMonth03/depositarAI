"""Check the keys shared by two website workers against disposable Redis."""

import json
from unittest import mock

from depositarai.api.shared.schemas import Feedback
from depositarai.website_backend import redis_scripts, redis_sessions
from depositarai.website_backend.sessions import SavedReply, SessionError
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)


class RedisScriptTests(SharedSessionsFixture):
    async def test_only_the_current_reply_follows_the_search(self):
        store = self.store_a
        token = await self.start(self.a)
        key = store._key(token)
        queue = key + ":queue"
        self.addAsyncCleanup(store.redis.delete, queue)
        self.enterContext(
            mock.patch.object(redis_sessions, "SNAPSHOT_QUEUE", queue)
        )
        previous = None
        for version in (0, 1):
            response = await self.turn(
                self.a, token, version, attempt=f"{version:032x}"
            )
            response.raise_for_status()
            session = await store.read(token, None)
            current = store._snapshot_key(key, session.snapshot_id)
            self.assertIsNotNone(await store.redis.get(current))
            self.assertGreater(await store.redis.pttl(queue), 0)
            if previous:
                self.assertIsNone(await store.redis.get(previous))
            previous = current
        await self.store_b.clear(token, None, bool)
        self.assertIsNone(await store.redis.get(current))

    async def test_reset_forgets_reply_even_if_generation_fails(self):
        store = self.store_a
        token = await self.start(self.a)
        response = await self.turn(self.a, token, 0, attempt="a" * 32)
        response.raise_for_status()
        session = await store.read(token, None)
        kept = store._snapshot_key(store._key(token), session.snapshot_id)
        self.assertIsNotNone(await store.redis.get(kept))
        generation = redis_sessions.KEY_PREFIX + "test-reply-generation"
        await store.redis.set(generation, "invalid", ex=60)
        self.addAsyncCleanup(store.redis.delete, generation)
        with (
            mock.patch.object(redis_sessions, "CACHE_GENERATION", generation),
            self.assertRaisesRegex(SessionError, "session_store_unavailable"),
        ):
            await store.clear(token, None, bool)
        self.assertIsNone(await store.redis.get(kept))

    async def test_creation_keeps_each_visitors_record(self):
        store = self.store_a
        first, session = await store.open("first", network="home")
        self.addAsyncCleanup(store.clear, first, "first", bool)
        with mock.patch(
            "secrets.token_urlsafe", side_effect=[first, "second"]
        ):
            second, _ = await store.open("second", network="home")
        self.addAsyncCleanup(store.clear, second, "second", bool)
        self.assertNotEqual(first, second)
        key = store._key(first)
        await store.read(first, "first")
        for name in (key + ":cache-generation", *store._indexes(session)):
            self.assertGreater(await store.redis.pttl(name), 0)
        async with store.turn(first, 0, "first"):
            with self.assertRaisesRegex(SessionError, "session_busy"):
                await store.clear(first, "first", bool)

    async def test_trace_window_counts_distinct_networks(self):
        store = self.backend(trace_allowance_key=b"w" * 32)
        index = store.trace_allowance_index
        self.addAsyncCleanup(store.redis.delete, index)
        with mock.patch.object(redis_sessions, "SESSION_CAPACITY", 1):
            self.assertTrue(await store.claim_trace_slot("one"))
            self.assertFalse(await store.claim_trace_slot("two"))
        self.assertGreater(await store.redis.pttl(index), 0)

    async def test_only_the_current_claim_can_publish_or_release(self):
        store = self.store_a
        token = await self.start(self.a)
        key = store._key(token)
        lease, ledger = key + ":turn", key + ":attempts"
        attempt = "a" * 32
        async with store.turn(token, 0, None, attempt=attempt):
            claim = await store.redis.get(lease)
            self.assertGreater(await store.redis.pttl(ledger), 0)
            self.assertGreater(await store.redis.pttl(lease), 0)
            await store.redis.delete(lease)
            async with self.store_b.turn(token, 0, None, attempt="b" * 32):
                winner = await store.redis.get(lease)
                old = claim.decode()
                reply = SavedReply(revision="a", result={}, context_used={})
                await store._save_help(key, old, (attempt, reply))
                await store._save_snapshot(key, reply, old)
                saved = store._snapshot_key(key, old)
                self.assertIsNone(await store.redis.get(key + ":reply:help"))
                self.assertIsNone(await store.redis.get(saved))
                await store._release_claim(key, old, "", 0)
                self.assertEqual(winner, await store.redis.get(lease))
                self.assertIn(attempt.encode(), await store.redis.get(ledger))

    async def test_stale_record_cannot_change_a_search(self):
        store = self.store_a
        token = await self.start(self.a)
        key = store._key(token)
        raw, old = await store._load(key, None)
        await self.turn(self.b, token, 0)
        current = await store.redis.get(key)
        lease = key + ":turn"
        args = (raw, "claim", 60000, 0, "", 64, 0)
        result = await store._script(
            redis_scripts.CLAIM,
            [key, lease, key + ":cache-generation", key + ":attempts"],
            *args,
        )
        self.assertEqual(0, result)
        self.assertEqual(0, await store._update(key, raw, old))
        result = await store._script(
            redis_scripts.CLEAR,
            [key, redis_sessions.CACHE_GENERATION, *store._indexes(old)],
            raw,
            0,
        )
        self.assertEqual(0, result)
        self.assertEqual(current, await store.redis.get(key))

    async def test_extension_requires_the_current_idle_record(self):
        store = self.store_a
        token = await self.start(self.a)
        key = store._key(token)
        stale = await store.redis.get(key)
        await self.turn(self.a, token, 0)
        raw, session = await store._load(key, None)
        keys = [
            key,
            key + ":turn",
            key + ":cache-generation",
            key + ":attempts",
            key + ":feedback",
            *store._indexes(session),
        ]

        async def extend(record, count):
            args = (record, count, 120000, 1800000, 1000)
            return await store._script(redis_scripts.EXTEND, keys, *args)

        self.assertEqual(0, await extend(raw, 1))
        await store.redis.pexpireat(key, session.expires_at_ms - 1740000)
        self.assertEqual(0, await extend(stale, 1))
        self.assertEqual(0, await extend(raw, 2))
        async with store.turn(token, 1, None):
            self.assertEqual(-2, await extend(raw, 1))

    async def test_help_belongs_to_the_idle_record_and_expires(self):
        store = self.store_a
        token = await self.start(self.a)
        key = store._key(token)
        attempt = "a" * 32
        self.upstream_a.status, self.upstream_a.reason = "rejected", "distress"
        self.upstream_a.log_without_question = True
        await self.turn(self.a, token, 0, attempt=attempt)
        help_key = key + ":reply:help"
        self.assertGreater(await store.redis.pttl(help_key), 0)
        keys = [key, key + ":turn", help_key]
        raw = await store.redis.get(key)
        async with store.turn(token, 0, None):
            self.assertIsNone(
                await store._script(
                    redis_scripts.TAKE_HELP, keys, raw, attempt
                )
            )
        self.assertIsNone(
            await store._script(redis_scripts.TAKE_HELP, keys, b"", attempt)
        )
        self.assertIsNotNone(await store.redis.get(help_key))
        for read in ("help", "unknown", "unknown"):
            _, status, _ = await store.reconcile(token, None, 0, [attempt])
            self.assertEqual(read, status)
        self.assertEqual(attempt.encode(), await store.redis.get(help_key))
        self.assertGreater(await store.redis.pttl(help_key), 0)
        await self.turn(self.b, token, 0)
        self.assertIsNone(await store.redis.get(help_key))

    async def test_feedback_keeps_each_choice_until_reset(self):
        store = self.store_a
        token = await self.start(self.a)
        session = await store.read(token, None)
        key = store._key(token) + ":feedback"
        for target in (1, 2):
            vote = Feedback(1, target, "helpful")
            self.assertIsNone(await store.save_feedback(token, session, vote))
            self.assertEqual(
                "helpful", await store.save_feedback(token, session, vote)
            )
        self.assertEqual(2, len(json.loads(await store.redis.get(key))))
        self.assertGreater(await store.redis.pttl(key), 0)
        await store.clear(token, None, bool)
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await store.save_feedback(token, session, vote)
