"""Check admission keys and the lifetime of cached scores."""

import asyncio
from collections.abc import Sequence
from statistics import median
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.website_backend.sessions import Sessions
from tests.support.session_cache_fixture import (
    GenerationCacheFixture,
    cache_api,
    cache_turn,
    open_session,
)

from .fixtures import AdmissionFixture


class WebAdmissionTests(AdmissionFixture):
    async def test_admission_key_is_derived_by_the_website_per_session(self):
        first, second = self.store.create(), self.store.create()
        forged = {
            "X-Depositar-Client": "f" * 64,
            "X-Depositar-Session": "f" * 64,
        }
        self.assertEqual(200, (await self.turn(first, **forged)).status_code)
        self.assertEqual(200, (await self.turn(second)).status_code)
        self.assertEqual(200, (await self.turn(first, 1)).status_code)
        keys = self.upstream.clients
        self.assertEqual(keys[0], self.store.client_key(self.store.get(first)))
        self.assertEqual(keys[0], keys[2])
        self.assertNotEqual(keys[0], keys[1])
        cache_keys = self.upstream.session_keys
        self.assertEqual(cache_keys[0], cache_keys[2])
        self.assertNotEqual(cache_keys[0], cache_keys[1])
        self.assertNotEqual(cache_keys[0], keys[0])
        for key in keys + cache_keys:
            self.assertRegex(key, "^[0-9a-f]{64}$")
            self.assertNotIn(key, {"f" * 64, first, second})

    async def test_reset_changes_cache_generation_for_both_apis(self):
        fixture = GenerationCacheFixture(self, self.store, self.store)
        await fixture.check_reset()

    async def test_late_cache_write_stays_in_the_retired_generation(self):
        fixture = GenerationCacheFixture(self, self.store, self.store)
        await fixture.check_late_write()

    async def test_mixed_topics_under_concurrent_admission(self):
        topics = ("coral reef", "forest canopy", "river quality") * 2
        identities = [f"{number:032x}" for number in range(len(topics))]
        sessions = [
            await open_session(self.store, identity) for identity in identities
        ]
        api = cache_api()
        # The overflow runs scope too, but never reaches the planner.
        api.backend.pause_on = "conversation_plan"
        queued = []
        degraded = 0
        for burst in range(4):
            if burst in (1, 2):
                token, _ = sessions[burst]
                await self.store.clear(token, None, bool)
                sessions[burst] = await open_session(
                    self.store, identities[burst]
                )
            replies = await self.cache_burst(api, sessions, topics)
            degraded += sum(reply.status == "degraded" for reply in replies)
            self.assertEqual(
                ["ok"] * 5 + ["degraded"], [reply.status for reply in replies]
            )
            queued.extend(reply.timing_ms["queue"] for reply in replies[1:5])
        translations = api.backend.count("conversation_translate")
        print(
            f"CPU cache fixture: turns=24 translations={translations} "
            f"queued={len(queued)} queue_median_ms={median(queued):.2f} "
            f"queue_max_ms={max(queued):.2f} degraded={degraded}/24"
        )
        self.assertEqual(7, translations)
        self.assertEqual(4, degraded)
        self.assertGreaterEqual(min(queued), 10)
        self.assertEqual(0, api.slots.used)

    async def cache_burst(
        self,
        api: ConversationEngine,
        sessions: Sequence[tuple[str, ScoreCacheSessionKey]],
        topics: Sequence[str],
    ):
        api.backend.entered.clear()
        api.backend.release.clear()
        queued = asyncio.Event()
        loop = asyncio.get_running_loop()
        admissions = 0

        def observe(event):
            nonlocal admissions
            if event == "queue":
                admissions += 1
                if admissions == 4:
                    # Measure ten milliseconds from the last admission.
                    loop.call_later(0.01, queued.set)

        with patch.object(api.slots, "observe", observe):
            turns = [
                asyncio.create_task(cache_turn(api, scope, topic))
                for (_, scope), topic in zip(sessions, topics, strict=True)
            ]
            try:
                async with asyncio.timeout(5):
                    await api.backend.entered.wait()
                    await queued.wait()
                    overflow = await turns[-1]
                    self.assertEqual(overflow.status, "degraded")
                    self.assertEqual(admissions, 4)
            finally:
                api.backend.release.set()
                replies = await asyncio.wait_for(asyncio.gather(*turns), 5)
        return replies

    def test_public_owner_sessions_share_one_key_per_process(self):
        alice, bob = "user:" + "a" * 64, "guest:" + "a" * 64

        def create(store: Sessions, owner: str):
            return store.get(store.create(owner), owner)

        session_a = create(self.store, alice)
        session_b = create(self.store, alice)
        first = self.store.client_key(session_a)
        self.assertEqual(first, self.store.client_key(session_b))
        self.assertNotEqual(
            first, self.store.client_key(create(self.store, bob))
        )
        self.assertNotIn("a" * 64, first)
        # Another process (a restart) derives unrelated keys.
        other = Sessions()
        self.assertNotEqual(first, other.client_key(create(other, alice)))
        self.assertNotEqual(
            self.store.cache_key(session_a), self.store.cache_key(session_b)
        )
