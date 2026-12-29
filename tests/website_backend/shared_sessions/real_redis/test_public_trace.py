"""Check which records stay local and how workers share trace allowances."""

import asyncio
from pathlib import Path
from unittest import mock

from tests.trace.fixtures import NOTICE_VERSION
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)


class SharedSessionsTests(SharedSessionsFixture):
    async def test_public_trace_allowance_is_atomic_across_releases(self):
        network = "2001:db8:ce00::/48"
        store = self.store_a
        index = store.trace_allowance_index
        key = store._trace_digest("trace-visitor:" + network)
        self.addAsyncCleanup(store._call, "ZREM", index, key)
        claims = await asyncio.gather(
            store.claim_trace_slot(network),
            self.store_b.claim_trace_slot(network),
        )
        self.assertEqual(sorted(claims), [False, True])
        # Expire the synthetic member without waiting for the actual window.
        await store._call("ZADD", index, "XX", 0, key)
        self.assertTrue(await self.store_b.claim_trace_slot(network))

    async def test_public_allowance_survives_session_password_rotation(self):
        network = "2001:db8:ce01::/48"
        original = self.store_a
        new_password = self.backend(password="e" * 64)
        new_key = self.backend(trace_allowance_key=b"r" * 32)
        for store in (original, new_key):
            self.addAsyncCleanup(
                store._call,
                "ZREM",
                store.trace_allowance_index,
                store._trace_digest("trace-visitor:" + network),
            )
        self.assertTrue(await original.claim_trace_slot(network))
        # Both website servers share the Redis data despite having different
        # session password settings. Authentication is outside this assertion.
        with mock.patch.object(new_password, "_script", original._script):
            self.assertFalse(await new_password.claim_trace_slot(network))
        self.assertTrue(await new_key.claim_trace_slot(network))

    async def test_trace_consent_stays_local_and_ordinary_sessions_use_redis(
        self,
    ):
        client, _, _ = self.website(
            "trace", trace_root=Path("/tmp/trace-fixture")
        )
        ordinary = await self.start(client)
        self.assertEqual(
            (await self.turn(self.b, ordinary, 0)).status_code, 200
        )
        response = await client.post(
            "/api/session",
            json={"capture": True, "consent_version": NOTICE_VERSION},
        )
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()["token"]
        self.assertTrue(response.json()["trace"]["enabled"])
        local = await self.turn(client, token, 0)
        self.assertEqual(local.status_code, 200, local.text)
        self.assertTrue(local.json()["trace"]["enabled"])
        self.assertEqual((await self.turn(self.b, token, 1)).status_code, 410)
        withdrawn = await client.patch(
            "/api/session",
            json={"capture": False},
            headers=self.bearer(token),
        )
        self.assertEqual(withdrawn.status_code, 200, withdrawn.text)
        self.assertFalse(withdrawn.json()["trace"]["enabled"])
        second = await self.turn(client, token, 1)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertFalse(second.json()["trace"]["enabled"])
