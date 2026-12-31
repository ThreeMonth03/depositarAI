"""Check when readiness needs a slot and when its cached result expires."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from depositarai.api.conversation import app as conversation_app
from depositarai.api.conversation import engine
from tests.api.conversation.fixtures.boundary import AdmissionCase
from tests.support.dataset_fixtures import KEY


class WorkflowAdmissionHTTPTests(AdmissionCase):
    async def ready(self):
        return await asyncio.wait_for(self.client.get("/readyz"), 20)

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
        self.entered.clear()
        second = self.queued("b" * 64)
        entered = asyncio.create_task(self.entered.wait())
        self.addAsyncCleanup(self.stop_owner, entered)
        async with asyncio.timeout(20):
            await asyncio.wait(
                {second, entered}, return_when=asyncio.FIRST_COMPLETED
            )
        self.assertEqual(2, self.started.count("scope"))
        readiness = await self.ready()
        self.assertEqual(200, readiness.status_code)
        self.assertEqual(1, self.started.count("ready"))
        self.assertFalse(first.done())
        self.assertFalse(second.done())
        self.release.set()
        for result in await asyncio.wait_for(
            asyncio.gather(first, second), 20
        ):
            self.assertEqual(200, result.status_code)
        self.assertEqual(2, self.started.count("scope"))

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
        self.assertEqual((await self.ready()).status_code, 200)
        self.tick = 30
        task = await self.hold_owner("scope")
        with patch("depositarai.api.shared.readiness.WAIT_SECONDS", 0.01):
            response = await self.ready()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["retry-after"], "2")
        self.assertEqual(self.started, ["scope"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 20)).status_code, 200)
        self.assertEqual((await self.ready()).status_code, 200)

    async def test_turn_waits_for_cold_readiness_before_any_stage(self):
        task = await self.hold_owner("ready")
        now = asyncio.get_running_loop().time()
        clock = SimpleNamespace(monotonic=lambda: now)
        with patch.object(engine, "time", clock):
            turn = self.queued(None)
            await self.waiting(1)
            self.assertEqual(self.started, ["ready"])
            now += 0.01
            self.release.set()
            self.assertEqual(
                (await asyncio.wait_for(task, 20)).status_code, 200
            )
            response = await asyncio.wait_for(turn, 20)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.started[:2], ["ready", "scope"])
        self.assertEqual(1, self.started.count("scope"))
        self.assertEqual(response.json()["timing_ms"]["queue"], 10)

    async def test_cached_readiness_stays_cheap_and_does_not_renew_its_age(
        self,
    ):
        cached = await self.ready()
        self.assertEqual(cached.status_code, 200)
        self.tick = 29
        task = await self.hold_owner("scope")
        response = await self.ready()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), cached.json())
        self.assertEqual(self.started, ["scope"])
        self.tick = 30
        with patch("depositarai.api.shared.readiness.WAIT_SECONDS", 0.01):
            expired = await self.ready()
        self.assertEqual(expired.status_code, 503)
        self.assertEqual(self.started, ["scope"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 20)).status_code, 200)
