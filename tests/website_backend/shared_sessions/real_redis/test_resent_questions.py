"""Check every order of a question with two workers that share Redis."""

import asyncio
from collections.abc import Iterator
from contextvars import ContextVar
from itertools import cycle, repeat
from unittest.mock import patch

from redis.exceptions import TimeoutError as RedisTimeoutError

from depositarai.website_backend import redis_scripts
from depositarai.website_backend.redis_sessions import TURN_LEASE_SECONDS
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)
from tests.website_backend.shared_sessions.resending_site import (
    GUEST,
    MemorySite,
    Request,
)
from tests.website_backend.shared_sessions.resent_questions import (
    LATE_WITNESSES,
    WITNESSES,
    World,
    rule_broken_at_the_end,
    walk,
)

# Redis has its own clock. This leaves each key of a search less time.
PASS_TIME = """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local keys = {''}
for i = 2, #ARGV do keys[i] = ARGV[i] end
local record = redis.call('GET', KEYS[1])
local reply = record and cjson.decode(record).snapshot_id
if type(reply) == 'string' then keys[#keys + 1] = ':reply:' .. reply end
for _, suffix in ipairs(keys) do
    local left = redis.call('PTTL', KEYS[1] .. suffix)
    if left > 0 then
        redis.call('PEXPIREAT', KEYS[1] .. suffix, ms + left - ARGV[1])
    end
end
"""
SUFFIXES = (":turn", ":attempts", ":cache-generation", ":reply:help")
# A rule, a short order that breaks it, and what a script lacks then.
MISTAKES = (
    (
        "only the holder of the lease saves or releases",
        "send, claim 1, lease expires, release 1, look up",
        "RELEASE",
        "if redis.call('GET', KEYS[1]) ~= ARGV[1] then return end",
    ),
    (
        "only the holder of the lease saves or releases",
        "send, claim 1, lease expires, charge 1, commit 1",
        "UPDATE",
        "return -1",
    ),
    (
        "a charged question never starts again",
        "send, claim 1, charge 1, release 1, send again, claim 1",
        "CLAIM",
        "return 3",
    ),
    (
        "nothing of the old search comes back",
        "send, New search, look up",
        "CLEAR",
        "forget(KEYS[1], KEYS[2], indexes)",
    ),
    (
        "a lost reply changes nothing",
        "send, claim 1, charge 1, commit 1, lose the reply, look up",
        "SAVE_SNAPSHOT",
        "redis.call('SET', KEYS[4], ARGV[2], 'PX', ttl)",
    ),
    (
        "both stores give the same answers",
        "send, send, claim 1, charge 1, commit 1, claim 1",
        "CLAIM",
        "if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end",
    ),
)
_request = ContextVar[Request | None]("request", default=None)


class RedisSite(MemorySite):
    """One visit to a site whose two workers keep their searches in Redis."""

    def __init__(self, owner, stores):
        super().__init__(owner)
        self.stores = stores

    async def arrive(self, request):
        """The worker reads the search, and waits before it claims it."""
        _request.set(request)

    async def expire(self, holder):
        """The worker is lost for longer than its lease, and goes on later."""
        store = self.stores[0]
        for token in self.tokens:
            await store.redis.eval(
                PASS_TIME,
                1,
                store._key(token),
                TURN_LEASE_SECONDS * 1000,
                *SUFFIXES,
            )

    async def leave(self):
        await super().leave()
        for token in self.tokens:
            await self.stores[0].clear(token, self.owner, bool)


class QuestionOrderTests(SharedSessionsFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # The test case records where each task began. That takes most of the
        # time of a walk.
        asyncio.get_running_loop().set_debug(False)
        self.losses: Iterator[str | None] = repeat(None)
        self.lost = set()
        for store in (self.store_a, self.store_b):
            store.redis.execute_command = self.command(
                store.redis.execute_command
            )

    def command(self, execute):
        """Hold each claim, and lose some replies of Redis to a write."""

        async def command(*args):
            script = args[1] if args[0] == "EVAL" else None
            request = _request.get()
            if script == redis_scripts.CLAIM and request is not None:
                await request.wait_for_claim()
            if script not in {redis_scripts.UPDATE, redis_scripts.RELEASE}:
                return await execute(*args)
            loss = next(self.losses)
            self.lost.add((script, loss))
            if loss == "before the write":
                raise RedisTimeoutError
            reply = await execute(*args)
            if loss == "after the write":
                raise RedisTimeoutError
            return reply

        return command

    async def walk(self, world, owner):
        stores = [self.store_a, self.store_b]
        return await walk(world, lambda: RedisSite(owner, stores))

    async def test_every_order_keeps_the_rules(self):
        met = await self.walk(World(late_workers=True, guest=True), GUEST)
        self.assertEqual({*WITNESSES, *LATE_WITNESSES}, met)

    async def test_a_lost_reply_of_redis_changes_no_answer(self):
        # Without a guest, "New search" ends a running question too.
        world = World(late_workers=True, guest=False, questions=(1, 1))
        # A second try of the same write has its reply.
        self.losses = cycle(
            ["before the write", None, "after the write", None]
        )
        await self.walk(world, None)
        writes = (redis_scripts.UPDATE, redis_scripts.RELEASE)
        losses = ("before the write", "after the write")
        for write in writes:
            for loss in losses:
                self.assertIn((write, loss), self.lost)

    async def test_a_mistake_breaks_its_rule(self):
        world = World(late_workers=True, guest=True)
        stores = [self.store_a, self.store_b]

        async def broken_rule(order):
            return await rule_broken_at_the_end(
                world, lambda: RedisSite(GUEST, stores), order
            )

        for rule, order, name, line in MISTAKES:
            script = getattr(redis_scripts, name)
            with self.subTest(order=order):
                self.assertEqual(1, script.count(line))
                self.assertIsNone(await broken_rule(order))
                with patch.object(
                    redis_scripts, name, script.replace(line, "")
                ):
                    self.assertEqual(rule, await broken_rule(order))
