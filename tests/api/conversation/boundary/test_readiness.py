"""Check when readiness needs a slot and when its cached result expires."""

import asyncio
from dataclasses import replace
from unittest.mock import patch

import httpx

from depositarai.api.conversation import app as conversation_app
from tests.api.conversation.fixtures.boundary import AdmissionCase
from tests.support.dataset_fixtures import KEY


class WorkflowAdmissionHTTPTests(AdmissionCase):
    async def test_pipelined_app_has_an_independent_readiness_request(self):
        await self.client.aclose()
        app = conversation_app.create_app(
            replace(self.settings, turn_slots=2), self.backend
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer " + KEY},
        )
        self.addAsyncCleanup(self.client.aclose)
        first = await self.hold_owner("scope")
        second = self.queued("b" * 64)
        async with asyncio.timeout(2):
            while self.started.count("scope") != 2:
                await asyncio.sleep(0.001)
        readiness = await asyncio.wait_for(self.client.get("/readyz"), 2)
        self.assertEqual(200, readiness.status_code)
        self.assertFalse(first.done())
        self.assertFalse(second.done())
        self.release.set()
        for result in await asyncio.wait_for(asyncio.gather(first, second), 2):
            self.assertEqual(200, result.status_code)

    async def test_uncached_readiness_waits_for_the_entire_turn(self):
        for stage in ("scope", "conversation_plan", "retrieve", "rerank"):
            with self.subTest(stage=stage):
                self.tick += 30
                task = await self.hold_owner(stage)
                ready = asyncio.create_task(self.client.get("/readyz"))
                self.addAsyncCleanup(self.stop_owner, ready)
                await self.waiting(1)
                self.assertNotIn("ready", self.started)
                self.release.set()
                self.assertEqual(
                    (await asyncio.wait_for(task, 2)).status_code, 200
                )
                self.assertEqual(
                    (await asyncio.wait_for(ready, 2)).status_code, 200
                )
                self.assertEqual("ready", self.started[-1])
                self.assertEqual(1, self.started.count("ready"))

    async def test_readiness_reports_busy_after_its_bounded_wait(self):
        self.assertEqual((await self.client.get("/readyz")).status_code, 200)
        self.tick = 30
        task = await self.hold_owner("scope")
        with patch("depositarai.api.shared.readiness.WAIT_SECONDS", 0.01):
            response = await asyncio.wait_for(self.client.get("/readyz"), 2)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["retry-after"], "2")
        self.assertEqual(self.started, ["scope"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)
        self.assertEqual((await self.client.get("/readyz")).status_code, 200)

    async def test_turn_waits_for_cold_readiness_before_any_stage(self):
        task = await self.hold_owner("ready")
        turn = self.queued(None)
        await self.waiting(1)
        self.assertEqual(self.started, ["ready"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)
        response = await asyncio.wait_for(turn, 2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.started[:2], ["ready", "scope"])
        self.assertGreater(response.json()["timing_ms"]["queue"], 0)

    async def test_cached_readiness_stays_cheap_and_does_not_renew_its_age(
        self,
    ):
        cached = await self.client.get("/readyz")
        self.assertEqual(cached.status_code, 200)
        self.tick = 29
        task = await self.hold_owner("scope")
        response = await asyncio.wait_for(self.client.get("/readyz"), 2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), cached.json())
        self.assertEqual(self.started, ["scope"])
        self.tick = 30
        with patch("depositarai.api.shared.readiness.WAIT_SECONDS", 0.01):
            expired = await asyncio.wait_for(self.client.get("/readyz"), 2)
        self.assertEqual(expired.status_code, 503)
        self.assertEqual(self.started, ["scope"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)
