"""Check the API adapter against the reranker service."""

import asyncio
import json
import os
import threading
import time
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.api import backend_operations
from depositarai.api.shared import backend_contract
from depositarai.api.shared.backend import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
    LocalBackend,
)
from depositarai.api.shared.stages import capture_stages
from depositarai.reranker import contract, model
from depositarai.reranker.server import Server

from .fixtures import CUDAOutOfMemoryError, batch_clock, batch_text, cpu_ranker


class RerankingBackend(LocalBackend):
    """The API's backend with ranking enabled and no other settings."""

    def dispatch(self, operation, payload):
        return backend_operations.run(
            operation, payload, SimpleNamespace(rerank_enabled=True)
        )


class APIClientTests(unittest.IsolatedAsyncioTestCase):
    """The API's rerank operation against the actual reranker server."""

    def setUp(self):
        self.ranker = cpu_ranker()
        self.server = Server(("127.0.0.1", 0), self.ranker)
        self.server.lock_wait = 0.2
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = "http://%s:%d" % self.server.server_address
        address = patch(
            "depositarai.api.backend_operations.service_address",
            return_value=self.origin,
        )
        address.start()
        self.addCleanup(address.stop)
        self.payload = {"query": "find data", "passages": ["one", "two"]}

    async def rerank(self):
        return await RerankingBackend().call("rerank", self.payload, 5)

    async def test_ranker_receives_the_backend_deadline(self):
        await self.rerank()
        deadline = self.ranker._score_batch.call_args.args[2]
        self.assertIsNotNone(deadline)
        self.assertLessEqual(deadline, time.monotonic() + 5)

    async def test_a_reranker_elsewhere_has_another_clock(self):
        """Its machine started earlier, so our deadline would be over there."""
        there = Mock(wraps=time, monotonic=lambda: time.monotonic() + 1e6)
        address = {"SEARCH_API_RERANKER_ADDRESS": self.origin + "/"}
        with (
            patch("depositarai.reranker.server.time", there),
            patch("depositarai.reranker.model.time", there),
        ):
            with self.assertRaises(BackendTimeout):
                await self.rerank()
            with patch.dict(os.environ, address):
                self.assertEqual([1, 0], (await self.rerank())["order"])

    async def test_ranking_crosses_the_backend_boundary(self):
        observed_prompt = "e" * 64
        with patch(
            "depositarai.reranker.server.PROMPT_SHA256", observed_prompt
        ):
            self.assertEqual(
                await self.rerank(),
                contract.rank_scores([1, 2])
                | {
                    "_reranker_digests": [
                        contract.MODEL_DIGESTS["float16"],
                        observed_prompt,
                    ]
                },
            )

    async def test_each_forward_reports_real_tokens_and_elapsed_time(self):
        del self.ranker._score_batch
        self.ranker.torch.inference_mode = nullcontext
        mask = Mock()
        mask.sum.return_value.item.return_value = 17
        self.ranker.tokenizer.pad.return_value = {"attention_mask": mask}
        self.ranker.model = Mock()
        logits = self.ranker.model.return_value.logits
        logits.view.return_value.cpu.return_value.tolist.return_value = [1, 2]
        plain = await self.rerank()
        with (
            capture_stages(True, metrics=True) as trace,
            patch.object(model, "perf_counter_ns", side_effect=[0, 123]),
        ):
            self.assertEqual(plain, await self.rerank())
        (row,) = trace.turn_data()["rerank_calls"]
        self.assertEqual(
            [{"prompt_eval_count": 17, "eval_count": 0, "eval_duration": 123}],
            row["batches"],
        )

    async def test_legacy_or_invalid_digests_leave_ranking_available(self):
        for value in (None, "invalid"):
            with (
                self.subTest(value=value),
                patch("depositarai.reranker.server.PROMPT_SHA256", str(value)),
            ):
                self.assertEqual(
                    await self.rerank(), contract.rank_scores([1, 2])
                )

    async def test_cuda_oom_retries_failed_batch_with_one_budget(self):
        self.payload["passages"] = [str(i) for i in range(10)]
        for overrun in (False, True):
            with self.subTest(overrun=overrun):
                clock, batches = time.monotonic(), []

                def score(encoded, indices, _deadline):
                    nonlocal clock
                    _, documents = batch_text(encoded, indices)
                    self.assertTrue(self.server.inference.locked())
                    batches.append(documents)
                    if overrun:
                        clock += contract.INFERENCE_BUDGET_S / 3
                    if documents == ["4", "5", "6", "7"]:
                        raise CUDAOutOfMemoryError("fixture allocation failed")
                    return [float(document) for document in documents]

                self.ranker._score_batch.side_effect = score
                with patch.object(
                    model, "time", SimpleNamespace(monotonic=lambda: clock)
                ):
                    if overrun:
                        with self.assertRaises(BackendFailure):
                            await self.rerank()
                    else:
                        self.assertEqual(
                            await self.rerank(),
                            contract.rank_scores(list(range(10)))
                            | {
                                "_reranker_digests": [
                                    contract.MODEL_DIGESTS["float16"],
                                    contract.PROMPT_SHA256,
                                ]
                            },
                        )
                retried = range(4, 5 if overrun else 10)
                self.assertEqual(
                    [["0", "1", "2", "3"], ["4", "5", "6", "7"]]
                    + [[str(i)] for i in retried],
                    batches,
                )
                self.assertFalse(self.server.inference.locked())

    async def test_reranker_busy_after_its_wait_is_reported_as_busy(self):
        with self.server.inference:
            with self.assertRaises(BackendBusy):
                await self.rerank()
        self.ranker._score_batch.assert_not_called()

    async def wait_for_queue(self, count):
        slot = self.server.inference
        for _ in range(200):
            with slot._changed:
                if len(slot._waiting) == count:
                    return
            await asyncio.sleep(0.005)
        self.fail(f"expected {count} queued rankings")

    def submit(self, query, passages, timeout):
        return asyncio.create_task(
            RerankingBackend().call(
                "rerank", {"query": query, "passages": passages}, timeout
            )
        )

    async def test_expired_waiter_frees_capacity_and_preserves_fifo(self):
        clock = batch_clock(self, backend_contract)
        short_timeout = 2
        self.server.lock_wait = contract.REQUEST_DEADLINE_S
        self.server.slots = threading.BoundedSemaphore(2)
        backend = RerankingBackend()
        tasks = []

        def submit(query, timeout=contract.REQUEST_DEADLINE_S):
            task = asyncio.create_task(
                backend.call(
                    "rerank", self.payload | {"query": query}, timeout
                )
            )
            tasks.append(task)
            return task

        try:
            with self.server.inference:
                expired = submit("short", timeout=short_timeout)
                await self.wait_for_queue(1)
                submit("first")
                await self.wait_for_queue(2)
                slot = self.server.inference
                with slot._changed:
                    clock.now += short_timeout
                    slot._changed.notify_all()
                with self.assertRaises(BackendTimeout):
                    await expired
                await self.wait_for_queue(1)
                self.assertTrue(
                    await asyncio.to_thread(
                        self.server.slots.acquire, timeout=5
                    )
                )
                self.server.slots.release()
                submit("second")
                await self.wait_for_queue(2)
                self.ranker._score_batch.assert_not_called()
            results = await asyncio.gather(*tasks[1:])
        finally:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual([item["order"] for item in results], [[1, 0]] * 2)
        self.assertEqual(
            [
                batch_text(*call.args[:2])[0]
                for call in self.ranker._score_batch.call_args_list
            ],
            ["first", "second"],
        )
        self.assertFalse(self.server.inference.locked())

    async def test_expired_active_ranking_stops_before_its_next_batch(self):
        clock = batch_clock(self, backend_contract)
        first, release_first = threading.Event(), threading.Event()
        batches, tasks = [], []
        short_timeout = 2

        def score(encoded, indices, _deadline):
            query, documents = batch_text(encoded, indices)
            batches.append((query, documents))
            if query == "long" and documents[0] == "0":
                first.set()
                self.assertTrue(release_first.wait(5))
            elif query == "short":
                # Expire the short request while its first batch owns the slot.
                clock.now += short_timeout + 0.125
            return [int(document) for document in documents]

        self.ranker._score_batch.side_effect = score
        self.server.lock_wait = contract.REQUEST_DEADLINE_S
        documents = [str(i) for i in range(8)]
        long = self.submit("long", documents, contract.REQUEST_DEADLINE_S)
        tasks.append(long)
        try:
            self.assertTrue(await asyncio.to_thread(first.wait, 5))
            expired = self.submit("short", documents, short_timeout)
            tasks.append(expired)
            await self.wait_for_queue(1)
            healthy = self.submit(
                "healthy", ["2", "1"], contract.REQUEST_DEADLINE_S
            )
            tasks.append(healthy)
            await self.wait_for_queue(2)
            release_first.set()
            with self.assertRaises(BackendTimeout):
                await expired
            self.assertEqual([0, 1], (await healthy)["order"])
            self.assertEqual(list(range(8)), (await long)["scores"])
        finally:
            release_first.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(
            batches,
            [
                ("long", documents[:4]),
                ("short", documents[:4]),
                ("healthy", ["2", "1"]),
                ("long", documents[4:]),
            ],
        )
        self.assertFalse(self.server.inference.locked())

    async def test_cancelled_adapter_stops_queued_and_active_work(self):
        entered, release, escaped = (threading.Event() for _ in range(3))
        batches = []

        def score(encoded, indices, _deadline):
            query, documents = batch_text(encoded, indices)
            batches.append(query)
            if query == "active":
                entered.set()
                if not release.wait(2):
                    escaped.set()
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.server.lock_wait = 2
        active = self.submit("active", ["p"] * 8, 5)
        tasks = [active]
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            queued = self.submit("queued", ["p"], 5)
            tasks.append(queued)
            await self.wait_for_queue(1)
            queued.cancel()
            await self.wait_for_queue(0)
            healthy = self.submit("healthy", ["p"], 2)
            tasks.append(healthy)
            await self.wait_for_queue(1)
            active.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await active
            release.set()
            self.assertEqual([0], (await healthy)["order"])
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertFalse(escaped.is_set())
        self.assertEqual(["active", "healthy"], batches)

    async def test_managed_slot_drains_cancelled_ranker_before_next_exchange(
        self,
    ):
        backend = RerankingBackend(turn_slots=2, scope_slots=1, answer_slots=1)
        entered, release, escaped = (threading.Event() for _ in range(3))
        batches = []

        def score(encoded, indices, _deadline):
            query, documents = batch_text(encoded, indices)
            batches.append(query)
            if query == "active":
                entered.set()
                if not release.wait(2):
                    escaped.set()
            return [1] * len(documents)

        def submit(query, passages):
            return asyncio.create_task(
                backend.call(
                    "rerank", {"query": query, "passages": passages}, 5
                )
            )

        self.ranker._score_batch.side_effect = score
        active = submit("active", ["p"] * 8)
        tasks = [active]
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            active.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await active
            healthy = submit("healthy", ["p"])
            tasks.append(healthy)
            slot = backend.model_slots._slots["rerank"]
            async with asyncio.timeout(1):
                while not slot._waiting():
                    await asyncio.sleep(0.001)
            self.assertEqual(batches, ["active"])
            release.set()
            self.assertEqual(
                [0], (await asyncio.wait_for(healthy, 2))["order"]
            )
            self.assertEqual(batches, ["active", "healthy"])
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertFalse(escaped.is_set())

    async def test_reranker_failure_is_not_reported_as_busy(self):
        self.ranker._score_batch.side_effect = RuntimeError("PRIVATE")
        with self.assertRaises(BackendFailure) as caught:
            await self.rerank()
        self.assertNotIsInstance(caught.exception, BackendBusy)
        self.assertNotIn("PRIVATE", str(caught.exception))

    async def test_only_the_rerankers_own_busy_reply_is_busy(self):
        url = self.origin + "/rerank"
        busy = json.dumps({"error": "busy"}).encode()
        for status, address, body in (
            (429, url, busy),
            (500, url, busy),
            (503, url, b'{"error": "ranking_unavailable"}'),
            (503, url, b'{"error": "busy", "error": "none"}'),
            (503, url, b"busy"),
            (503, "http://elsewhere.invalid:8001/rerank", busy),
        ):
            with (
                self.subTest(status=status, address=address, body=body),
                patch(
                    "depositarai.api.backend_operations.UrllibTransport"
                ) as transport,
            ):
                transport.return_value.send.return_value = SimpleNamespace(
                    status=status, url=address, body=body
                )
                with self.assertRaises(BackendFailure) as caught:
                    await self.rerank()
                self.assertNotIsInstance(caught.exception, BackendBusy)
