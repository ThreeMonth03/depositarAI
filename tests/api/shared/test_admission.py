"""Protect shared admission capacity, fairness and cleanup."""

import asyncio
import unittest
from contextlib import suppress

from depositarai.api.shared.admission import Busy, ConcurrencyLimit, FairQueue


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_public_capacity_keeps_a_private_slot_available(self):
        slots = ConcurrencyLimit(2, private_reserve=1)
        async with slots.claim(public=True):
            with self.assertRaises(Busy):
                async with slots.claim(public=True):
                    self.fail("public claim used reserved capacity")
            async with slots.claim():
                pass
        async with slots.claim(public=True):
            async with slots.claim():
                pass

    async def test_capacity_rejects_excess_claims_without_consuming_a_slot(
        self,
    ):
        slots = ConcurrencyLimit(2)
        async with slots.claim():
            async with slots.claim():

                async def excess_claim():
                    async with slots.claim():
                        self.fail(
                            "an excess request entered the protected work"
                        )

                with self.assertRaisesRegex(Busy, "^service busy$"):
                    await asyncio.wait_for(excess_claim(), timeout=1)
            async with slots.claim():
                pass

    async def test_exception_releases_capacity_for_the_next_request(self):
        slots = ConcurrencyLimit(1)
        with self.assertRaisesRegex(ValueError, "^request failed$"):
            async with slots.claim():
                raise ValueError("request failed")
        async with slots.claim():
            pass

    async def test_cancelling_a_pending_request_releases_capacity(self):
        slots = ConcurrencyLimit(1)
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold_slot():
            async with slots.claim():
                entered.set()
                await release.wait()

        task = asyncio.create_task(hold_slot())
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            async with slots.claim():
                pass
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

    def start(self, client, *, hold=True, network=None, release=None):
        async def run():
            async with self.queue.claim(client, network):
                self.order.append(client)
                if hold:
                    await (self.release if release is None else release).wait()

        task = asyncio.create_task(run())
        self.tasks.append(task)
        return task

    async def waiting(self, count):
        await until(lambda: len(self.queue._line) == count)

    async def test_full_public_line_keeps_a_private_place_available(self):
        self.queue = FairQueue(1, waiting=2, private_reserve=1)
        self.start("running", network="public-a")
        await until(lambda: self.order == ["running"])
        public = self.start("public", network="public-b")
        await self.waiting(1)
        with self.assertRaises(Busy):
            async with self.queue.claim("excess", "public-c"):
                self.fail("public claim used reserved capacity")
        private = self.start("private")
        await until(lambda: len(self.queue._private) == 1)
        with self.assertRaisesRegex(Busy, "waiting line full"):
            async with self.queue.claim("another private"):
                self.fail("The reserve adds no room to a full line")
        self.release.set()
        await asyncio.wait_for(asyncio.gather(public, private), 2)

    async def test_public_waiter_runs_before_a_later_private_claim(self):
        self.queue = FairQueue(1, waiting=2, private_reserve=1, wait_seconds=1)
        async with self.queue.claim("running"):
            public = self.start("public", network="guest", hold=False)
            await self.waiting(1)
            private = self.start("private")
            await until(lambda: len(self.queue._private) == 1)
        # The private search stays open until the public search finishes.
        await asyncio.wait_for(public, 2)
        self.release.set()
        await asyncio.wait_for(private, 2)
        self.assertEqual(["public", "private"], self.order)

    async def test_a_cancelled_private_waiter_does_not_skip_the_next_one(self):
        self.queue = FairQueue(1, waiting=4, private_reserve=1)
        async with self.queue.claim("running"):
            self.start("a", network="a", hold=False)
            self.start("b", network="b", hold=False)
            gone = self.start("gone")
            self.start("private", hold=False)
            await until(lambda: len(self.queue._private) == 2)
            gone.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.assertEqual(["a", "private", "b"], self.order)

    async def test_public_and_private_take_turns_under_continuing_load(self):
        self.queue = FairQueue(1, waiting=4, private_reserve=1)
        public_done, private_done = asyncio.Event(), asyncio.Event()
        async with self.queue.claim("running"):
            self.start("public-a", network="a", release=public_done)
            public_b = self.start("public-b", network="b", hold=False)
            await self.waiting(2)
            self.start("private-a", release=private_done)
            await until(lambda: len(self.queue._private) == 1)
        await until(lambda: len(self.order) == 1)
        self.assertEqual(["public-a"], self.order)
        public_done.set()
        await until(lambda: len(self.order) == 2)
        self.assertEqual(["public-a", "private-a"], self.order)

        private_b = self.start("private-b", hold=False)
        await until(lambda: len(self.queue._private) == 1)
        private_done.set()
        await asyncio.wait_for(asyncio.gather(public_b, private_b), 2)
        self.assertEqual(
            ["public-a", "private-a", "public-b", "private-b"], self.order
        )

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

    async def test_one_network_waits_in_one_place_for_all_its_clients(self):
        self.queue.waiting = 4
        self.start("a", network="n")
        await until(lambda: self.order == ["a"])
        # The running claim holds no waiting place, so one more may wait.
        self.start("b", network="n")
        await self.waiting(1)
        for client in ("c", "d", None):
            with (
                self.subTest(client=client),
                self.assertRaisesRegex(Busy, "^network already waiting$"),
            ):
                async with self.queue.claim(client, "n"):
                    self.fail("a second waiter from one network ran")
        self.assertEqual({"a", "b"}, self.queue._clients)
        # Other networks and callers without a network still find places.
        self.start("e", network="m")
        self.start("f")
        await self.waiting(3)
        self.release.set()
        await until(lambda: self.queue.used == 0)
        self.assertEqual(["a", "b", "e", "f"], self.order)
        self.assertEqual({}, self.queue._networks)

    async def test_networks_take_turns_while_one_keeps_sending(self):
        self.queue.waiting = 4
        done = {}

        def hold(client, network):
            done[client] = asyncio.Event()

            async def run():
                async with self.queue.claim(client, network):
                    self.order.append(client)
                    await done[client].wait()

            self.tasks.append(asyncio.create_task(run()))

        async def finish(client, running):
            done[client].set()
            await until(lambda: self.order[-1] == running)

        hold("a1", "n")
        await until(lambda: self.order == ["a1"])
        # Network n sends from two new clients whenever it may queue again;
        # only one of them gets a place.
        hold("a2", "n"), hold("a2x", "n"), hold("b1", "m")
        await self.waiting(2)
        await finish("a1", "a2")
        hold("a3", "n"), hold("a3x", "n")
        await finish("a2", "b1")
        hold("b2", "m")
        await finish("b1", "a3")
        hold("a4", "n"), hold("a4x", "n")
        await finish("a3", "b2")
        self.assertEqual(["a1", "a2", "b1", "a3", "b2"], self.order)
        for client in ("b2", "a4"):
            done[client].set()
        await until(lambda: self.queue.used == 0)
        self.assertEqual(["a1", "a2", "b1", "a3", "b2", "a4"], self.order)

    async def test_a_network_place_frees_when_its_waiter_leaves(self):
        self.start("a")
        await until(lambda: self.order == ["a"])
        self.queue.wait_seconds = 0.01
        with self.assertRaisesRegex(Busy, "^waited too long$"):
            async with self.queue.claim("b", "n"):
                self.fail("a request ran after its wait deadline")
        self.assertEqual({}, self.queue._networks)
        self.queue.wait_seconds = 5
        gone = self.start("c", network="n")
        await self.waiting(1)
        gone.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await gone
        self.assertEqual({}, self.queue._networks)
        self.start("d", network="n")
        await self.waiting(1)
        self.release.set()
        await until(lambda: self.queue.used == 0)
        self.assertEqual(["a", "d"], self.order)

    async def test_handoff_preserves_a_new_waiter_from_the_same_network(self):
        async with self.queue.claim("running"):
            self.start("first", network="n")
            await self.waiting(1)
            # The next client runs before the handed-off waiter resumes.
            self.start("second", network="n")
        await self.waiting(1)
        await until(lambda: self.order == ["first"])
        with self.assertRaisesRegex(Busy, "network already waiting"):
            async with self.queue.claim("third", "n"):
                self.fail("Two clients waited for one network")

    async def test_caller_budget_can_end_before_the_queue_limit(self):
        with self.assertRaises(Busy):
            async with self.queue.claim("late", wait_seconds=0):
                self.fail("An expired request started")
        self.assertEqual(0, self.queue.used)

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

    async def test_readiness_and_search_take_turns_while_both_wait(self):
        async def probe(name):
            async with self.queue.priority(5):
                self.order.append(name)
                await self.release.wait()

        async with self.queue.claim("running"):
            self.start("first", hold=False)
            self.start("second", hold=False)
            self.tasks.append(asyncio.create_task(probe("ready")))
            await self.waiting(2)
            await until(lambda: self.queue._first)
        await until(lambda: self.order == ["ready"])
        self.tasks.append(asyncio.create_task(probe("again")))
        await until(lambda: self.queue._first)
        self.release.set()
        await asyncio.gather(*self.tasks)
        self.assertEqual(["ready", "first", "again", "second"], self.order)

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
