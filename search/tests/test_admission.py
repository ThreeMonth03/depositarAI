"""Protect shared admission capacity, fairness and cleanup."""

import asyncio
from contextlib import suppress
import unittest

from search.api.shared.admission import Busy, FairQueue, Slots


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_capacity_rejects_excess_claims_without_consuming_a_slot(
        self,
    ):
        slots = Slots(2)
        async with slots.claim():
            self.assertEqual(1, slots.used)
            async with slots.claim():
                self.assertEqual(2, slots.used)

                async def excess_claim():
                    async with slots.claim():
                        self.fail(
                            "an excess request entered the protected work"
                        )

                with self.assertRaisesRegex(Busy, "^service busy$"):
                    await asyncio.wait_for(excess_claim(), timeout=1)
                self.assertEqual(2, slots.used)
            self.assertEqual(1, slots.used)
        self.assertEqual(0, slots.used)

    async def test_exception_releases_capacity_for_the_next_request(self):
        slots = Slots(1)
        with self.assertRaisesRegex(ValueError, "^request failed$"):
            async with slots.claim():
                raise ValueError("request failed")
        self.assertEqual(0, slots.used)
        async with slots.claim():
            self.assertEqual(1, slots.used)
        self.assertEqual(0, slots.used)

    async def test_cancelling_a_pending_request_releases_capacity(self):
        slots = Slots(1)
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold_slot():
            async with slots.claim():
                entered.set()
                await release.wait()

        task = asyncio.create_task(hold_slot())
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            self.assertEqual(1, slots.used)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(0, slots.used)
            async with slots.claim():
                self.assertEqual(1, slots.used)
            self.assertEqual(0, slots.used)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0)


class FairQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.queue = FairQueue(1, waiting=2, wait_seconds=5)
        self.order, self.tasks = [], []
        self.release = asyncio.Event()

    async def asyncTearDown(self):
        self.release.set()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def start(self, client, *, hold=True):
        async def run():
            async with self.queue.claim(client):
                self.order.append(client)
                if hold:
                    await self.release.wait()

        task = asyncio.create_task(run())
        self.tasks.append(task)
        return task

    async def waiting(self, count):
        await until(lambda: len(self.queue._line) == count)

    async def test_waiting_clients_run_in_arrival_order(self):
        holder = self.start("a")
        await until(lambda: self.order == ["a"])
        second, third = self.start("b"), self.start("c")
        await self.waiting(2)
        self.release.set()
        await asyncio.wait_for(asyncio.gather(holder, second, third), 2)
        self.assertEqual(["a", "b", "c"], self.order)
        self.assertEqual(0, self.queue.used)
        self.assertEqual(set(), self.queue._clients)

    async def test_full_line_rejects_at_once_without_taking_a_place(self):
        self.start("a")
        await until(lambda: self.order == ["a"])
        self.start("b"), self.start("c")
        await self.waiting(2)
        with self.assertRaisesRegex(Busy, "^waiting line full$") as caught:
            async with self.queue.claim("d"):
                self.fail("a request beyond the line ran")
        self.assertEqual(2, caught.exception.retry_after)
        self.assertNotIn("d", self.queue._clients)
        self.assertEqual(2, len(self.queue._line))

    async def test_one_client_holds_at_most_one_place(self):
        self.start("a")
        await until(lambda: self.order == ["a"])
        for client in ("a", None):
            if client is None:
                self.start(None)
                await self.waiting(1)
            with (
                self.subTest(client=client),
                self.assertRaisesRegex(Busy, "^client already admitted$"),
            ):
                async with self.queue.claim(client):
                    self.fail("a second claim for one client ran")
        self.assertEqual(1, len(self.queue._line))
        self.release.set()
        await until(lambda: self.queue.used == 0)
        async with self.queue.claim("a"):
            self.assertEqual(1, self.queue.used)

    async def test_wait_deadline_rejects_and_leaves_the_line(self):
        self.queue.wait_seconds = 0.01
        holder = self.start("a")
        await until(lambda: self.order == ["a"])
        with self.assertRaisesRegex(Busy, "^waited too long$"):
            async with self.queue.claim("b"):
                self.fail("a request ran after its wait deadline")
        self.assertEqual([], list(self.queue._line))
        self.assertNotIn("b", self.queue._clients)
        self.release.set()
        await asyncio.wait_for(holder, 2)
        self.assertEqual(0, self.queue.used)

    async def test_cancelled_waiter_frees_its_place_and_client(self):
        holder = self.start("a")
        await until(lambda: self.order == ["a"])
        gone, kept = self.start("b"), self.start("c")
        await self.waiting(2)
        gone.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await gone
        self.assertEqual(1, len(self.queue._line))
        self.assertNotIn("b", self.queue._clients)
        again = self.start("b")
        await self.waiting(2)
        self.release.set()
        await asyncio.wait_for(asyncio.gather(holder, kept, again), 2)
        self.assertEqual(["a", "c", "b"], self.order)
        self.assertEqual(0, self.queue.used)

    async def test_cancellation_after_handoff_passes_the_slot_on(self):
        async with self.queue.claim("a"):
            handed, next_in_line = self.start("b"), self.start("c")
            await self.waiting(2)
        # The slot went to "b" on release; it is cancelled before resuming.
        handed.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await handed
        await until(lambda: self.order == ["c"])
        self.assertEqual(1, self.queue.used)
        self.release.set()
        await asyncio.wait_for(next_in_line, 2)
        self.assertEqual(0, self.queue.used)

    async def test_failure_releases_the_slot_and_client(self):
        with self.assertRaisesRegex(ValueError, "^request failed$"):
            async with self.queue.claim("a"):
                raise ValueError("request failed")
        self.assertEqual(0, self.queue.used)
        self.assertEqual(set(), self.queue._clients)

    async def test_priority_claim_goes_ahead_of_waiting_clients(self):
        holder = self.start("a")
        await until(lambda: self.order == ["a"])
        client = self.start("b")
        await self.waiting(1)

        async def readiness():
            async with self.queue.priority(5):
                self.order.append("ready")

        first = asyncio.create_task(readiness())
        self.tasks.append(first)
        await until(lambda: len(self.queue._first) == 1)
        with self.assertRaisesRegex(Busy, "^priority claim pending$"):
            async with self.queue.priority(5):
                self.fail("a second priority claim ran")
        self.release.set()
        await asyncio.wait_for(asyncio.gather(holder, client, first), 2)
        self.assertEqual(["a", "ready", "b"], self.order)

    async def test_priority_wait_is_bounded_and_keeps_client_order(self):
        holder = self.start("a")
        await until(lambda: self.order == ["a"])
        client = self.start("b")
        await self.waiting(1)
        with self.assertRaisesRegex(Busy, "^waited too long$"):
            async with self.queue.priority(0.01):
                self.fail("readiness ran during a turn")
        self.assertEqual([], list(self.queue._first))
        self.release.set()
        await asyncio.wait_for(asyncio.gather(holder, client), 2)
        self.assertEqual(["a", "b"], self.order)

    async def test_retry_hint_follows_recent_claim_durations(self):
        now = [0.0]
        queue = FairQueue(1, clock=lambda: now[0])
        self.assertEqual(2, queue.retry_after())
        for seconds, expected in ((7.2, 8), (100.0, 30), (0.0, 25)):
            async with queue.claim("a"):
                now[0] += seconds
            self.assertEqual(expected, queue.retry_after())


if __name__ == "__main__":
    unittest.main()
