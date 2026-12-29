"""Check queue capacity, private places, and limits per client and network."""

import asyncio

from tests.api.conversation.fixtures.boundary import AdmissionCase


class WorkflowAdmissionHTTPTests(AdmissionCase):
    async def test_public_waiters_cannot_use_the_private_place(self):
        holder = await self.hold_owner("scope")
        waiting = [
            self.queued(str(index) * 64, key * 64)
            for index, key in enumerate("abc")
        ]
        await self.waiting(3)
        self.assert_plain(
            await asyncio.wait_for(self.turn("d" * 64, "e" * 64), 2)
        )
        private = self.queued("f" * 64)
        await self.waiting(4)
        self.release.set()
        # The first public waiter runs before the private one. Start
        # checking the private reply only after its predecessors finish.
        for request in (holder, waiting[0]):
            self.assertEqual((await request).status_code, 200)
        response = await asyncio.wait_for(private, 2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        for request in waiting[1:]:
            self.assertEqual(
                (await asyncio.wait_for(request, 2)).status_code, 200
            )

    async def test_clients_wait_in_line_one_place_each(self):
        task = await self.hold_owner("scope")
        first, second = self.queued("b" * 64), self.queued("c" * 64)
        await self.waiting(2)
        for client in ("b" * 64, None):
            with self.subTest(client=client):
                self.assert_plain(await asyncio.wait_for(self.turn(client), 2))
        invalid = await self.turn("B" * 64)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(
            self.started, ["scope", "scope", "retrieve", "scope", "retrieve"]
        )
        self.release.set()
        for request in (task, first, second):
            response = await asyncio.wait_for(request, 2)
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.started.count("scope"), 5)

    async def test_one_network_waits_in_one_place_for_its_clients(self):
        task = await self.hold_owner("scope")
        network = "d" * 64
        first = self.queued("b" * 64, network)
        await self.waiting(1)
        self.assert_plain(
            await asyncio.wait_for(self.turn("c" * 64, network), 2)
        )
        other = self.queued("c" * 64, "e" * 64)
        await self.waiting(2)
        for invalid in ("D" * 64, "d" * 63, "203.0.113.0/24"):
            with self.subTest(network=invalid):
                response = await self.turn("f" * 64, invalid)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.started, ["scope", "scope", "retrieve"])
        self.release.set()
        for request in (task, first, other):
            response = await asyncio.wait_for(request, 2)
            self.assertEqual(response.status_code, 200)
        self.assertEqual({}, self.line._networks)

    async def test_four_visitors_from_one_or_four_networks(self):
        # Hold both kinds of search until all four have arrived.
        release = asyncio.Event()
        running, plain = asyncio.Event(), asyncio.Event()
        call = self.backend.call

        async def hold(operation, payload, timeout):
            if operation in ("scope", "retrieve") and "message" not in payload:
                (running if operation == "scope" else plain).set()
                await release.wait()
            return await call(operation, payload, timeout)

        self.backend.call = hold
        for networks, expected in (
            ("aaaa", (1, 1, 1, 1)),
            ("abcd", (1, 3, 0, 0)),
        ):
            with self.subTest(networks=networks):
                running.clear()
                plain.clear()
                release.clear()
                requests = [
                    self.queued(str(i) * 64, network * 64)
                    for i, network in enumerate(networks)
                ]
                try:
                    await running.wait()
                    await self.waiting(expected[1])
                    if expected[2]:
                        await plain.wait()
                        await asyncio.wait(
                            requests, return_when=asyncio.FIRST_COMPLETED
                        )
                    # Running, waiting, searching plainly, refused.
                    self.assertEqual(
                        (
                            self.line.used,
                            len(self.line._line),
                            int(plain.is_set()),
                            sum(task.done() for task in requests),
                        ),
                        expected,
                    )
                finally:
                    release.set()
                replies = await asyncio.gather(*requests)
                outcomes = [
                    reply.json()["error"]["code"]
                    if reply.status_code == 429
                    else reply.json()["status"]
                    for reply in replies
                ]
                self.assertCountEqual(
                    outcomes,
                    ["ok"] * (expected[0] + expected[1])
                    + ["degraded"] * expected[2]
                    + ["busy"] * expected[3],
                )

    async def test_waiting_line_is_bounded_and_a_cancelled_waiter_leaves(self):
        task = await self.hold_owner("scope")
        waiting = [self.queued(str(n) * 64) for n in range(4)]
        await self.waiting(4)
        self.assert_plain(await asyncio.wait_for(self.turn("e" * 64), 2))
        waiting[0].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting[0]
        await self.waiting(3)
        waiting[0] = self.queued("0" * 64)
        await self.waiting(4)
        self.release.set()
        for request in (task, *waiting):
            response = await asyncio.wait_for(request, 2)
            self.assertEqual(response.status_code, 200)
        self.assertEqual(0, self.line.used)
