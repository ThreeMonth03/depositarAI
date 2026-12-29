"""Check how a full queue handles condition edits and plain searches."""

import asyncio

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
        response = await asyncio.wait_for(self.turn("b" * 64), 2)
        self.assert_plain(response)
        self.assertGreaterEqual(response.json()["timing_ms"]["queue"], 10)
        self.assertEqual(self.started, ["scope", "scope", "retrieve"])
        self.release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)
