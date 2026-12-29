"""Check that failures and cancellation release the shared slot."""

import asyncio

from tests.api.conversation.fixtures.boundary import AdmissionCase


class WorkflowAdmissionHTTPTests(AdmissionCase):
    async def test_failed_readiness_releases_capacity_for_a_turn(self):
        self.backend.fail = "ready"
        self.assertEqual((await self.client.get("/readyz")).status_code, 503)
        self.backend.fail = None
        self.assertEqual((await self.turn()).status_code, 200)

    async def test_failed_turn_releases_capacity_for_readiness(self):
        self.backend.fail = "scope"
        with self.assertLogs("depositarai.api.conversation", level="WARNING"):
            failed = await self.turn()
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(failed.headers.get_list("retry-after"), ["2"])
        self.backend.fail = None
        self.assertEqual((await self.client.get("/readyz")).status_code, 200)

    async def test_cancelled_readiness_releases_capacity_for_a_turn(self):
        task = await self.hold_owner("ready")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.cleaned.is_set())
        self.hold = None
        self.assertEqual((await self.turn()).status_code, 200)

    async def test_cancelled_turn_releases_capacity_for_readiness(self):
        task = await self.hold_owner("scope")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.cleaned.is_set())
        self.hold = None
        self.assertEqual((await self.client.get("/readyz")).status_code, 200)
