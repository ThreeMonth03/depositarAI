"""Check that cancellation and deadlines release capacity."""

import asyncio
from typing import Any
from unittest.mock import patch

from tests.api.retrieval.fixtures.ranking import RetrievalCase


class RetrievalTests(RetrievalCase):
    async def test_cancellation_releases_retrieval_capacity(self):
        entered = asyncio.Event()

        async def slow(*_args: Any):
            entered.set()
            await asyncio.Event().wait()

        self.backend.call = slow
        task = asyncio.create_task(self.search())
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.engine.retrieval_slots.used, 0)

    async def test_cancellation_releases_reranking_capacity(self):
        entered = asyncio.Event()
        original = self.backend.call

        async def slow_rerank(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                entered.set()
                await asyncio.Event().wait()
            return await original(operation, payload, timeout)

        self.backend.call = slow_rerank
        task = asyncio.create_task(self.search())
        await asyncio.wait_for(entered.wait(), 1)
        self.assertEqual(self.engine.reranker.slots.used, 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.engine.reranker.slots.used, 0)

    async def test_deadline_releases_reranking_capacity(self):
        original = self.backend.call

        async def slow_rerank(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                await asyncio.Event().wait()
            return await original(operation, payload, timeout)

        with (
            patch.object(self.backend, "call", slow_rerank),
            patch("depositarai.api.retrieval.rerank.REQUEST_DEADLINE_S", 0.05),
        ):
            expired = await asyncio.wait_for(self.search(), 1)
        self.assertEqual(expired["warnings"], ["rerank_timeout"])
        self.assertEqual(self.engine.reranker.slots.used, 0)
        self.assertEqual((await self.search())["rerank_status"], "applied")
