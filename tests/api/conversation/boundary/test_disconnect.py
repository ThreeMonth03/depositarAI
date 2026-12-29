"""Check that disconnects release running turns and waiting clients."""

import asyncio
from unittest.mock import patch

from depositarai.api.conversation.app import create_app
from depositarai.api.shared.admission import FairQueue
from tests.api.conversation.fixtures.boundary import ASGICase


class ConversationASGITests(ASGICase):
    async def test_disconnect_cancels_backend_and_releases_global_admission(
        self,
    ):
        started, cancelled, disconnect = (asyncio.Event() for _ in range(3))
        original_call = self.backend.call

        async def blocking_call(operation, payload, timeout):
            # Only the admitted turn blocks; a plain search still runs.
            if operation != "scope" or "message" in payload:
                return await original_call(operation, payload, timeout)
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        with patch.object(self.backend, "call", blocking_call):
            task = asyncio.create_task(
                self.exchange(self.scope(), self.receiver(disconnect))
            )
            self.addAsyncCleanup(self.cancel_task, task)
            await asyncio.wait_for(started.wait(), timeout=2)

            stays = self.receiver(asyncio.Event())
            overloaded = await asyncio.wait_for(
                self.exchange(self.scope(), stays), timeout=2
            )
            status, _headers, value = self.response(overloaded)
            self.assertEqual(status, 200)
            self.assertEqual(value["status"], "degraded")
            disconnect.set()
            await asyncio.wait_for(task, timeout=2)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.backend.call, original_call)

        disconnect.clear()
        recovered = await asyncio.wait_for(
            self.exchange(self.scope(), self.receiver(disconnect)), timeout=2
        )
        self.assertEqual(self.response(recovered)[0], 200)

    async def test_disconnect_while_waiting_frees_the_client_place(self):
        started, release = asyncio.Event(), asyncio.Event()
        original_call = self.backend.call

        async def first_call_waits(operation, payload, timeout):
            if not started.is_set():
                started.set()
                await release.wait()
            return await original_call(operation, payload, timeout)

        def request(disconnect, client=b"c" * 64):
            scope = self.scope()
            scope["headers"].append((b"x-depositar-client", client))
            task = asyncio.create_task(
                self.exchange(scope, self.receiver(disconnect))
            )
            self.addAsyncCleanup(self.cancel_task, task)
            return task

        queued = asyncio.Event()

        def observe(event):
            if event == "queue":
                queued.set()

        self.app = create_app(
            self.settings, self.backend, queue=FairQueue(observe=observe)
        )
        with patch.object(self.backend, "call", first_call_waits):
            first = request(asyncio.Event(), b"a" * 64)
            await asyncio.wait_for(started.wait(), 2)
            gone = asyncio.Event()
            waiting = request(gone)
            await asyncio.wait_for(queued.wait(), 2)
            self.assertFalse(waiting.done())
            gone.set()
            await asyncio.wait_for(waiting, 2)
            # Its place and client key were released: the same client waits
            # again instead of being rejected as already admitted.
            queued.clear()
            again = request(asyncio.Event())
            await asyncio.wait_for(queued.wait(), 2)
            self.assertFalse(again.done())
            release.set()
            self.assertEqual(
                self.response(await asyncio.wait_for(first, 2))[0], 200
            )
            self.assertEqual(
                self.response(await asyncio.wait_for(again, 2))[0], 200
            )
