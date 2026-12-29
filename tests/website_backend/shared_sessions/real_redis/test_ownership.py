"""Check per-owner and network limits and Redis permissions."""

import asyncio
import os
from unittest import mock

from redis.exceptions import ResponseError

from depositarai.api.shared.schemas import Feedback
from depositarai.website_backend import redis_scripts, redis_sessions
from depositarai.website_backend.redis_sessions import KEY_PREFIX
from depositarai.website_backend.sessions import SavedReply, SessionError
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)


class SharedSessionsTests(SharedSessionsFixture):
    async def session_keys(self, token):
        """Return the keys of a session that exist, and where it counts."""
        redis, key = self.store_a.redis, self.store_a._key(token)
        script = """
local held = {}
for _, suffix in ipairs(ARGV) do
    if redis.call('GET', KEYS[1] .. suffix) then
        held[#held + 1] = suffix
    end
end
-- The website may not list these indexes. This changes nothing, and answers
-- only if the index has the session.
for i = 2, #KEYS do
    if redis.call('ZADD', KEYS[i], 'XX', 'INCR', 0, KEYS[1]) then
        held[#held + 1] = KEYS[i]
    end
end
return held
"""
        indexes = [
            KEY_PREFIX + "live",
            KEY_PREFIX + "owner:" + self.store_a._identity("owner:a"),
            *(
                KEY_PREFIX + "network:" + self.store_a._digest("cap:" + name)
                for name in ("home", "phone")
            ),
        ]
        suffixes = ("", ":cache-generation", ":turn", ":attempts", ":feedback")
        held = await redis.eval(
            script, 1 + len(indexes), key, *indexes, *suffixes
        )
        return {name.decode() for name in held}

    async def test_a_new_session_ends_the_oldest_idle_one_of_its_owner(self):
        a, b = self.store_a, self.store_b
        other = await self.open_owned(a, owner="owner:b")
        first = await self.open_owned(a)
        await a.save_feedback(
            first,
            await a.read(first, "owner:a"),
            Feedback(1, 1, "helpful"),
        )
        with self.assertRaisesRegex(SessionError, "attempt_failed"):
            for _ in range(2):
                async with a.turn(first, 0, "owner:a", attempt="1" * 32):
                    pass
        self.assertLessEqual(
            {"", ":cache-generation", ":attempts", ":feedback"},
            await self.session_keys(first),
        )
        second = await self.open_owned(b, network="phone")
        # Everything of the first session goes, also from its other network.
        third = await self.open_owned(b, network="phone")
        self.assertEqual(set(), await self.session_keys(first))
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await a.read(first, "owner:a")
        for token, owner in (
            (other, "owner:b"),
            (second, "owner:a"),
            (third, "owner:a"),
        ):
            self.assertEqual(0, (await a.read(token, owner)).version)

    async def test_a_new_session_never_ends_a_running_search(self):
        a, b = self.store_a, self.store_b
        first = await self.open_owned(a)
        async with a.turn(first, 0, "owner:a") as session:
            await self.open_owned(b)
            third = await self.open_owned(b)
            async with b.turn(third, 0, "owner:a"):
                with self.assertRaises(SessionError) as refused:
                    await self.open_owned(b)
                self.assertEqual(
                    (429, "session_busy"),
                    (refused.exception.status, refused.exception.code),
                )
            session.version += 1
        self.assertEqual(1, (await b.read(first, "owner:a")).version)
        self.assertEqual(0, (await b.read(third, "owner:a")).version)

    async def test_a_refused_session_leaves_the_earlier_ones(self):
        store = self.backend(network_capacity=2)
        own = []
        for _ in range(2):
            own.append(await self.open_owned(store))
            # Redis knows only the millisecond in which a session ends. Two
            # sessions with the same one have no order.
            await asyncio.sleep(0.002)
        for owner in ("owner:b", "owner:c"):
            await self.open_owned(store, network="phone", owner=owner)
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await self.open_owned(store, network="phone")
        for token in own:
            await store.read(token, "owner:a")
        # In a full network, the ended session makes the room for the new one.
        await self.open_owned(store)
        with self.assertRaisesRegex(SessionError, "session_expired"):
            await store.read(own[0], "owner:a")

    async def test_sessions_opened_at_once_keep_the_limit_of_the_owner(self):
        stores = [self.store_a, self.store_b] * 6
        tokens = await asyncio.gather(*map(self.open_owned, stores))
        found = [await self.session_keys(token) for token in tokens]
        self.assertEqual(2, sum(map(bool, found)), found)

    async def test_an_ended_session_takes_its_kept_reply_along(self):
        store, attempt = self.store_a, "a" * 32
        body = (await self.turn(self.a, await self.start(self.a), 0)).json()
        saved_reply = SavedReply(
            revision="a" * 40,
            result=body["result"],
            context_used=body["context_used"],
        )
        for ends in ("cleared", "replaced"):
            with self.subTest(ends):
                token = await self.open_owned(store)
                async with store.turn(
                    token, 0, "owner:a", attempt=attempt
                ) as session:
                    session.version = 1
                    session.last_attempt = attempt
                    session.saved_reply = saved_reply
                kept = store._snapshot_key(
                    store._key(token), session.snapshot_id
                )
                _, status, reply = await self.store_b.reconcile(
                    token, "owner:a", 0, [attempt]
                )
                self.assertEqual("committed", status)
                self.assertEqual(saved_reply, reply)
                if ends == "cleared":
                    await store.clear(token, "owner:a", bool)
                else:
                    for _ in range(2):
                        await self.open_owned(store)
                self.assertIsNone(await store.redis.get(kept))
                with self.assertRaisesRegex(SessionError, "session_expired"):
                    await store.reconcile(token, "owner:a", 0, [attempt])

    async def test_the_permissions_of_an_older_release_only_lose_the_help(
        self,
    ):
        # A rollback can restore the old list, without the right to ZRANGE.
        # ZREVRANGE takes the same arguments, and no release allows it.
        from redis.exceptions import NoPermissionError

        with self.assertRaises(NoPermissionError):
            await self.store_a.redis.zrevrange("depositar:session:", 0, -1)
        older = redis_scripts.CREATE.replace("'ZRANGE'", "'ZREVRANGE'")
        self.assertNotEqual(redis_scripts.CREATE, older)
        with mock.patch.object(redis_scripts, "CREATE", older):
            own = [await self.open_owned(self.store_a) for _ in range(2)]
            with self.assertRaises(SessionError) as refused:
                await self.open_owned(self.store_a)
        self.assertEqual(
            (429, "session_capacity"),
            (refused.exception.status, refused.exception.code),
        )
        for token in own:
            self.assertEqual(
                0, (await self.store_b.read(token, "owner:a")).version
            )

    async def test_network_and_turn_limits_are_shared(self):
        a, b = [
            self.backend(network_capacity=1, max_turns=1) for _ in range(2)
        ]
        token, _ = await a.open("owner:a", network="example", capture=False)
        self.addAsyncCleanup(a.clear, token, "owner:a", bool)
        with self.assertRaisesRegex(SessionError, "session_capacity"):
            await b.open("owner:b", network="example", capture=False)
        await b.clear(token, "owner:b", bool)
        async with b.turn(token, 0, "owner:a") as session:
            session.version += 1
        with self.assertRaisesRegex(SessionError, "turn_limit"):
            async with a.turn(token, 1, "owner:a"):
                self.fail("an exhausted session acquired a new turn")

    async def test_acl_restricts_commands_and_keys(self):
        from redis.asyncio import Redis
        from redis.exceptions import AuthenticationError, NoPermissionError

        async with Redis(
            host=os.environ["DEPOSITAR_TEST_SESSION_REDIS_HOST"],
            port=int(os.getenv("DEPOSITAR_TEST_SESSION_REDIS_PORT", "6379")),
            protocol=2,
        ) as unauthenticated:
            with self.assertRaises(AuthenticationError):
                await unauthenticated.get("depositar:session:live")

        with self.assertRaises(NoPermissionError):
            await self.store_a.redis.get("unrelated:quota")
        with self.assertRaises(NoPermissionError):
            await self.store_a.redis.config_get("appendonly")

    async def test_the_website_can_list_the_sessions_of_one_visitor_only(
        self,
    ):
        from redis.exceptions import NoPermissionError

        store = self.store_a
        key = store._key(await self.open_owned(store))
        session = store._owned(await store.redis.get(key), "owner:a")
        live, owned, network = store._indexes(session)
        self.assertEqual(
            [key.encode()], await store.redis.zrange(owned, 0, -1)
        )
        script = "return redis.call('ZRANGE', KEYS[1], 0, -1)"
        for name in (live, network, key, redis_sessions.SNAPSHOT_QUEUE):
            with self.subTest(name=name):
                with self.assertRaises(NoPermissionError):
                    await store.redis.zrange(name, 0, -1)
                with self.assertRaisesRegex(ResponseError, "No permissions"):
                    await store.redis.eval(script, 1, name)
