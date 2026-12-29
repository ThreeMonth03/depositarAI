"""Check that cancellation preserves only a current summary offer."""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from unittest.mock import Mock, patch

import httpx

from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.shared.admission import FairQueue
from depositarai.http_server.app_events import OverviewEvent
from depositarai.website_backend import upstream as private
from depositarai.website_backend.boundary import problem
from depositarai.website_backend.redis_sessions import RedisSessions
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.turn import queue_overview
from depositarai.website_backend.upstream import Upstream
from tests.support.dataset_fixtures import IDS, KEY
from tests.support.web_support import SETTINGS

from .fixtures import OverviewUpstream
from .pending import PendingOverviewFixture


class BusyOverviewTests(PendingOverviewFixture):
    async def test_a_new_turn_while_waiting_stops_the_old_summary(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                await self.check_new_turn_while_waiting(shared)

    async def test_a_reset_while_waiting_is_no_failure(self):
        await self.check_new_turn_while_waiting(False, reset=True)

    async def check_new_turn_while_waiting(self, shared, *, reset=False):
        request = OverviewRequest(
            query="Coastal surveys",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = self.pending(request)
        upstream = OverviewUpstream(None)
        store = (
            RedisSessions("example.test", "fixture") if shared else Sessions()
        )
        self.addAsyncCleanup(store.close)
        token = "a" * 43
        latest = replace(session, overview=None)
        if shared:
            self.enterContext(
                patch.object(store, "_load", return_value=(b"old", session))
            )
            self.enterContext(
                patch.object(store, "_update", return_value=True)
            )
            self.enterContext(
                patch.object(
                    store,
                    "_load_turn",
                    return_value=(b"new", latest, None, None),
                )
            )
        else:
            session.expires = store.clock() + 60
            store.items[token] = session
            latest = session

        waiting = asyncio.Event()
        line = FairQueue(1, observe=lambda _: waiting.set())
        event = OverviewEvent("r", "s", 1)
        async with store.overview(token, None, 1) as held:
            async with line.claim("other"):
                pending = asyncio.create_task(
                    queue_overview(
                        held,
                        1,
                        upstream,
                        line,
                        problem,
                        event,
                        latest=lambda: store.read(token, None),
                    )
                )
                await waiting.wait()
                self.assertIsNone(session.overview)
                if reset:
                    store.items.clear()
                else:
                    latest.advance_turn()
                    latest.overview_version = 2
                    latest.overview = request
            response = await pending
        self.assertEqual(409, response.status_code)
        self.assertEqual(
            "overview_unavailable", response.data["error"]["code"]
        )
        self.assertEqual([], upstream.overviews)
        self.assertIs(None if reset else request, latest.overview)
        self.assertEqual("cancelled", event.outcome)

    async def test_a_withdrawal_while_waiting_asks_for_no_record(self):
        session = self.pending(
            OverviewRequest(
                query="Coastal surveys",
                catalog_manifest_sha256="b" * 64,
                dataset_ids=IDS[:2],
            )
        )
        session.capture_enabled = True
        session.overview_trace = (1, 1, "r")
        waiting = asyncio.Event()
        line = FairQueue(1, observe=lambda _: waiting.set())
        upstream, trace = OverviewUpstream(None), Mock()
        async with line.claim("other"):
            pending = asyncio.create_task(
                queue_overview(
                    session,
                    1,
                    upstream,
                    line,
                    problem,
                    OverviewEvent("r", "s", 1),
                    trace=trace,
                )
            )
            await waiting.wait()
            self.assertIsNone(session.overview)
            session.capture_enabled = False
        await pending
        self.assertEqual([{}], upstream.options)

    async def test_cancelled_local_queue_preserves_only_current_offer(self):
        request = OverviewRequest(
            query="Coastal surveys",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        for newer in (False, True):
            with self.subTest(order=("queue", "cancel"), newer=newer):
                session = self.pending(request)
                session.capture_enabled = True
                session.overview_trace = (1, 0, "r")
                trace = Mock()
                upstream = OverviewUpstream(None)
                event = OverviewEvent("r", "s", 1)

                def cancel(point):
                    self.assertEqual("queue", point)
                    if newer:
                        session.advance_turn()
                        session.overview_version = 2
                    task.cancel()

                line = FairQueue(1, observe=cancel)
                async with line.claim("other"):
                    task = asyncio.create_task(
                        queue_overview(
                            session,
                            1,
                            upstream,
                            line,
                            problem,
                            event,
                            trace=trace,
                        )
                    )
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                self.assertEqual([], upstream.overviews)
                self.assertEqual("cancelled", event.outcome)
                self.assertIs(None if newer else request, session.overview)
                trace.finish_overview.assert_not_called()
                if not newer:
                    done = await queue_overview(
                        session,
                        1,
                        upstream,
                        line,
                        problem,
                        event,
                        trace=trace,
                    )
                    self.assertEqual(200, done.status_code)
                    trace.finish_overview.assert_called_once()

    async def test_cancelled_wait_returns_only_the_current_offer(self):
        for wait in (
            "load",
            "take",
            "queue",
            "latest",
            "version",
            "request",
            "body",
            "close",
        ):
            for newer in (False, True):
                for cleanup in ("restore load", "restore write", None):
                    if cleanup and (
                        wait in {"load", "request", "body", "close"}
                        or (newer and cleanup == "restore write")
                    ):
                        continue
                    with self.subTest(order=(wait, cleanup), newer=newer):
                        await self.cancel_wait(wait, newer, cleanup)

    def summary_transport(self, cancel, sent):
        class Reply(httpx.AsyncByteStream):
            async def __aiter__(self):
                cancel("body")
                await asyncio.sleep(0)
                yield (
                    b'{"status":"none","sentences":[],"revision":"'
                    + b"b" * 40
                    + b'"}'
                )

            async def aclose(self):
                cancel("close")
                await asyncio.sleep(0)

        async def exchange(outgoing):
            if outgoing.method == "GET":
                cancel("version")
                await asyncio.sleep(0)
                return httpx.Response(
                    200, json={"conversation_contract_version": 999}
                )
            sent.append(outgoing.url.path)
            cancel("request")
            await asyncio.sleep(0)
            return httpx.Response(200, stream=Reply())

        return httpx.MockTransport(exchange)

    def stand_in_for_redis(self, store, stored, cancel, reached):
        async def load(key, owner):
            cancel("restore load" if reached else "load")
            await asyncio.sleep(0)
            return b"record", replace(stored)

        async def update(key, raw, value):
            stored.overview = value.overview
            cancel("take" if value.overview is None else "restore write")
            await asyncio.sleep(0)
            return True

        self.enterContext(patch.object(store, "_load", load))
        self.enterContext(patch.object(store, "_update", update))

    async def cancel_wait(self, wait, newer, cleanup):
        request = OverviewRequest(
            query="Coastal surveys",
            place="near:65000100",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        stored = self.pending(request)
        store = RedisSessions("example.test", "fixture")
        self.addAsyncCleanup(store.close)
        token = "a" * 43
        reached, sent = [], []
        event = OverviewEvent("r", "s", 1)
        line = FairQueue(1, observe=lambda _: cancel("queue"))
        upstream = Upstream(SETTINGS)

        def cancel(point):
            if point not in (wait, cleanup):
                return
            reached.append(point)
            if point == wait and newer:
                stored.advance_turn()
                stored.overview_version = 2
            task.cancel()

        self.stand_in_for_redis(store, stored, cancel, reached)

        async def latest():
            cancel("latest")
            await asyncio.sleep(0)
            return stored

        async def ask():
            async with store.overview(token, None, 1) as held:
                await queue_overview(
                    held, 1, upstream, line, problem, event, latest=latest
                )

        factory = httpx.AsyncClient
        with (
            patch.object(private, "read_secret", return_value=KEY),
            patch.object(
                httpx,
                "AsyncClient",
                side_effect=lambda **options: factory(
                    transport=self.summary_transport(cancel, sent),
                    **options,
                ),
            ),
        ):
            async with AsyncExitStack() as stack:
                if wait == "queue":
                    await stack.enter_async_context(line.claim("other"))
                task = asyncio.create_task(ask())
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual([wait, cleanup] if cleanup else [wait], reached)
        self.assertEqual(len(reached), task.cancelling())
        dispatched = wait in {"request", "body", "close"}
        self.assertEqual(["/v1/overview"] if dispatched else [], sent)
        self.assertEqual(0, line.used)
        self.assertEqual(2 if newer else 1, stored.version)
        self.assertIs(
            None if newer or dispatched else request, stored.overview
        )
        if wait not in {"load", "take"}:
            self.assertEqual("cancelled", event.outcome)

    async def test_cancellation_is_recorded_and_propagated(self):
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        upstream = OverviewUpstream(None)
        upstream.overview_error = asyncio.CancelledError()
        session = self.pending(request)
        event = OverviewEvent("r", "s", 1)
        with self.assertRaises(asyncio.CancelledError):
            await queue_overview(
                session,
                1,
                upstream,
                FairQueue(1),
                problem,
                event,
            )
        self.assertEqual("cancelled", event.fields(False)["outcome"])
        self.assertIsNone(session.overview)
