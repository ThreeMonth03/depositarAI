"""Check how a full queue handles condition edits and plain searches."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation import engine
from tests.api.conversation.fixtures.boundary import AdmissionCase


class WorkflowAdmissionHTTPTests(AdmissionCase):
    async def test_condition_edit_uses_the_search_queue_and_never_falls_back(
        self,
    ):
        owner = await self.hold_owner("scope")
        client, network = "a" * 64, "b" * 64
        body = {
            "state": {"topic": "氣候", "time": {"start": "2024", "end": None}},
            "edit": {"op": "remove", "group": "time"},
        }
        headers = {
            "X-Depositar-Client": client,
            "X-Depositar-Client-Network": network,
        }
        waiting = asyncio.create_task(
            self.client.post("/v1/turn", json=body, headers=headers)
        )
        self.addAsyncCleanup(self.stop_owner, waiting)
        await self.waiting(1)
        duplicate = await self.client.post(
            "/v1/turn",
            json=body,
            headers={**headers, "X-Depositar-Client": "c" * 64},
        )
        self.assertEqual(429, duplicate.status_code, duplicate.text)
        self.assertIn("retry-after", duplicate.headers)
        self.assertEqual(["scope"], self.started)
        self.release.set()
        self.assertEqual(200, (await owner).status_code)
        edited = await waiting
        self.assertEqual(200, edited.status_code, edited.text)
        self.assertIsNone(edited.json()["state"]["time"])
        self.assertEqual(1, self.started.count("scope"))
        self.assertEqual(1, self.started.count("conversation_plan"))

    async def test_wait_deadline_checks_the_subject_before_plain_search(self):
        self.line.wait_seconds = 0.01
        task = await self.hold_owner("scope")
        loop = asyncio.get_running_loop()
        now = loop.time()

        def expire():
            nonlocal now
            now += self.line.wait_seconds

        # Advance only after the waiter has armed its deadline.
        self.line.observe = lambda event: loop.call_soon(expire)
        with (
            patch.object(loop, "time", lambda: now),
            patch.object(engine, "time", SimpleNamespace(monotonic=loop.time)),
        ):
            response = await self.turn("b" * 64)
        self.assert_plain(response)
        self.assertEqual(response.json()["timing_ms"]["queue"], 10)
        self.assertEqual(self.started, ["scope", "scope", "retrieve"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)
