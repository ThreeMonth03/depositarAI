"""Check admission and retries when the ranker is busy."""

import asyncio
import json
from collections.abc import Mapping, Sequence
from math import ceil
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api import backend_operations
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.rerank import rank_when_free
from depositarai.api.shared.backend import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
    LocalBackend,
)
from depositarai.reranker.contract import (
    DEADLINE_HEADER,
    LOCK_WAIT_S,
    MODEL_REVISION,
    REQUEST_DEADLINE_S,
    rank_scores,
)
from depositarai.reranker.model import INFERENCE_BATCH_SIZE
from depositarai.transport.http import HTTPRequest
from tests.api.retrieval.fixtures.ranking import RetrievalCase
from tests.support.dataset_fixtures import IDS, RetrievalFixture


class RetrievalTests(RetrievalCase):
    async def test_busy_reranker_keeps_original_cards_without_queuing(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                entered.set()
                await release.wait()
            return await original(operation, payload, timeout)

        self.backend.call = call
        first = asyncio.create_task(self.search())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            second = await asyncio.wait_for(self.search(), 1)
            self.assertEqual(second["rerank_status"], "fallback")
            self.assertEqual(second["warnings"], ["rerank_busy"])
            self.assertEqual(second["cards"][0]["dataset_id"], IDS[0])
        finally:
            release.set()
            result = await first
        self.assertEqual(result["rerank_status"], "applied")
        self.assertEqual(self.engine.reranker.slots.used, 0)

    def reranker_answers(
        self,
        answers: Sequence[Exception | Mapping[str, Any] | None],
        *,
        wait: float = LOCK_WAIT_S,
        pause_delay: float = 0,
        batch_seconds: float = 0,
    ):
        """Answer each rerank attempt in turn on a simulated clock.

        ``None`` lets the fixture rank, an exception is raised and anything
        else is returned. A busy answer first takes the reranker's ``wait``
        for its lock. Each successful micro-batch takes ``batch_seconds``.

        :return: the clock, each attempt's timeout and each pause.
        """
        clock, timeouts, pauses = [0.0], [], []
        answers, original = iter(answers), self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation != "rerank":
                return await original(operation, payload, timeout)
            timeouts.append(timeout)
            answer = next(answers)
            if isinstance(answer, BackendBusy):
                clock[0] += wait
            if isinstance(answer, Exception):
                raise answer
            if answer is None:
                batches = ceil(len(payload["passages"]) / INFERENCE_BATCH_SIZE)
                clock[0] += batches * batch_seconds
                return await original(operation, payload, timeout)
            return answer

        async def sleep(seconds: float):
            pauses.append(seconds)
            clock[0] += seconds + pause_delay

        self.backend.call = call
        for target, value in (
            ("time", SimpleNamespace(monotonic=lambda: clock[0])),
            (
                "asyncio",
                SimpleNamespace(
                    sleep=sleep,
                    timeout=asyncio.timeout,
                    get_running_loop=asyncio.get_running_loop,
                ),
            ),
        ):
            patcher = patch(
                "depositarai.api.retrieval.rerank." + target, value
            )
            if target == "time":
                timer = patch(
                    "depositarai.api.retrieval.search_run.time", value
                )
                timer.start()
                self.addCleanup(timer.stop)
            patcher.start()
            self.addCleanup(patcher.stop)
        return clock, timeouts, pauses

    async def test_busy_reranker_is_asked_again_within_its_deadline(self):
        clock, timeouts, pauses = self.reranker_answers(
            [BackendBusy("busy"), BackendBusy("busy"), None], batch_seconds=0.1
        )
        result = await self.search()
        self.assertEqual(result["rerank_status"], "applied")
        self.assertEqual(result["warnings"], [])
        self.assertEqual(
            [c["dataset_id"] for c in result["cards"]], IDS[:5][::-1]
        )
        # Each attempt gets what is left of one request deadline.
        self.assertEqual(timeouts, [REQUEST_DEADLINE_S, 5.75, 3.25])
        self.assertEqual(pauses, [0.25, 0.5])
        self.assertAlmostEqual(clock[0], 4.95)

    async def test_busy_retries_send_the_original_absolute_deadline(self):
        clock, sent = [100.0], []
        original_deadline = 108.125
        backend = LocalBackend()
        payload = {"query": "climate", "passages": ["fixture"]}

        def dispatch(operation: str, payload: dict[str, Any]):
            return backend_operations.run(
                operation, payload, SimpleNamespace(rerank_enabled=True)
            )

        def send(request: HTTPRequest, **_bounds: Any):
            sent.append(int(dict(request.headers)[DEADLINE_HEADER]))
            clock[0] += LOCK_WAIT_S
            busy = len(sent) < 3
            return SimpleNamespace(
                url=request.url,
                headers=(),
                status=503 if busy else 200,
                body=b'{"error":"busy"}' if busy else success,
            )

        async def attempt(left: float):
            # Delay crossing the API/adapter boundary on every attempt.
            clock[0] += 0.125
            return await backend.call("rerank", payload, left)

        async def pause(seconds: float):
            clock[0] += seconds

        async def inline(executor, run, *args):
            return run(*args)

        success = json.dumps(rank_scores([1])).encode()
        fake = SimpleNamespace(monotonic=lambda: clock[0])
        with (
            patch.object(
                asyncio.get_running_loop(), "run_in_executor", inline
            ),
            patch("depositarai.api.retrieval.rerank.time", fake),
            patch("depositarai.api.shared.backend_contract.time", fake),
            patch(
                "depositarai.api.retrieval.rerank.asyncio",
                SimpleNamespace(sleep=pause, timeout=asyncio.timeout),
            ),
            patch.object(backend, "dispatch", dispatch),
            patch(
                "depositarai.api.backend_operations.UrllibTransport"
            ) as transport,
            patch(
                "depositarai.api.backend_operations.service_address",
                return_value="http://x",
            ),
        ):
            transport.return_value.send.side_effect = send
            self.assertEqual(
                rank_scores([1]),
                await rank_when_free(attempt, original_deadline),
            )
        self.assertEqual([108125] * 3, sent)

    async def test_busy_retry_stops_when_the_pause_exhausts_the_budget(self):
        _, timeouts, pauses = self.reranker_answers(
            [BackendBusy("busy"), None], pause_delay=REQUEST_DEADLINE_S
        )
        result = await self.search()
        self.assertEqual(result["warnings"], ["rerank_timeout"])
        self.assertEqual(timeouts, [REQUEST_DEADLINE_S])
        self.assertEqual(pauses, [0.25])

    async def test_busy_retry_stays_busy_when_the_slot_wait_no_longer_fits(
        self,
    ):
        for wait, pause_delay, expected_pauses in (
            (5.75, 0, []),
            (LOCK_WAIT_S, 3.75, [0.25]),
        ):
            with self.subTest(wait=wait, pause_delay=pause_delay):
                self.backend = RetrievalFixture()
                self.engine = RetrievalEngine(self.backend, self.settings)
                _, timeouts, pauses = self.reranker_answers(
                    [BackendBusy("busy")], wait=wait, pause_delay=pause_delay
                )
                result = await self.search()
                self.assertEqual(result["rerank_status"], "fallback")
                self.assertEqual(result["warnings"], ["rerank_busy"])
                self.assertEqual(
                    [c["dataset_id"] for c in result["cards"]], IDS[:5]
                )
                self.assertEqual(timeouts, [REQUEST_DEADLINE_S])
                self.assertEqual(pauses, expected_pauses)

    async def test_still_busy_reranker_falls_back_within_its_deadline(self):
        # A reranker that waited for its lock each time leaves room for
        # three attempts; one that refuses at once is paused between four.
        for wait, attempts in ((LOCK_WAIT_S, 3), (0, 4)):
            with self.subTest(wait=wait):
                self.backend = RetrievalFixture()
                self.engine = RetrievalEngine(self.backend, self.settings)
                clock, timeouts, pauses = self.reranker_answers(
                    [BackendBusy("PRIVATE")] * 4, wait=wait
                )
                result = await self.search()
                self.assertEqual(result["rerank_status"], "fallback")
                self.assertEqual(result["warnings"], ["rerank_busy"])
                self.assertEqual(
                    [c["dataset_id"] for c in result["cards"]], IDS[:5]
                )
                self.assertEqual(len(timeouts), attempts)
                self.assertEqual(len(pauses), attempts - 1)
                self.assertLessEqual(clock[0], REQUEST_DEADLINE_S)
                # No attempt starts unable to wait out the lock.
                self.assertTrue(all(t > LOCK_WAIT_S for t in timeouts))
                self.assertNotIn("PRIVATE", str(result))

    async def test_other_rerank_failures_are_not_asked_again(self):
        invalid = {"order": [0], "model_revision": MODEL_REVISION}
        for answers, warning in (
            ([BackendFailure("PRIVATE")], "rerank_unavailable"),
            ([BackendTimeout("PRIVATE")], "rerank_timeout"),
            ([invalid], "rerank_unavailable"),
            # A failure after a busy answer is still a failure.
            (
                [BackendBusy("busy"), BackendFailure("PRIVATE")],
                "rerank_unavailable",
            ),
        ):
            with self.subTest(answers=answers):
                self.backend = RetrievalFixture()
                self.engine = RetrievalEngine(self.backend, self.settings)
                _, timeouts, pauses = self.reranker_answers(answers)
                result = await self.search()
                self.assertEqual(result["rerank_status"], "fallback")
                self.assertEqual(result["warnings"], [warning])
                self.assertEqual(len(timeouts), len(answers))
                self.assertEqual(len(pauses), len(answers) - 1)
