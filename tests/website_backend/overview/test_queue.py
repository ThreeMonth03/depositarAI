"""Check the time budget, fairness and retries of the summary queue."""

import asyncio
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, patch

import httpx

from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.shared.admission import FairQueue
from depositarai.http_server.app_events import OverviewEvent
from depositarai.website_backend import overview
from depositarai.website_backend import upstream as private
from depositarai.website_backend.sessions import Session, SessionError
from depositarai.website_backend.upstream import Upstream, UpstreamError
from tests.support.dataset_fixtures import IDS, KEY
from tests.support.web_support import SETTINGS

from .fixtures import OverviewUpstream
from .pending import PendingOverviewFixture


class BusyOverviewTests(PendingOverviewFixture):
    async def test_failed_session_read_keeps_the_unsent_overview(self):
        request = OverviewRequest(
            query="水質",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = self.pending(request)
        upstream = OverviewUpstream(None)
        line = FairQueue(1)
        latest = AsyncMock(
            side_effect=SessionError(503, "session_store_unavailable")
        )
        first = await self.summarize(session, upstream, line, latest=latest)
        self.assertEqual(503, first.status_code)
        self.assertEqual("unavailable", first.data["error"]["code"])
        # The page waits these seconds before the next try.
        self.assertEqual("2", first.headers["Retry-After"])
        self.assertEqual([], upstream.overviews)
        retry = await self.summarize(session, upstream, line)
        self.assertEqual(200, retry.status_code)
        self.assertEqual(1, len(upstream.overviews))

    async def test_failed_version_check_allows_retry_before_dispatch(self):
        request = OverviewRequest(
            query="水質",
            place="near:65000100",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = self.pending(request)
        upstream = Upstream(SETTINGS)
        line = FairQueue(1)
        with patch.object(upstream, "_version", side_effect=UpstreamError):
            first = await self.summarize(session, upstream, line)
        self.assertEqual(503, first.status_code)
        self.assertEqual("unavailable", first.data["error"]["code"])
        retry = await self.summarize(session, OverviewUpstream(None), line)
        self.assertEqual(200, retry.status_code)

    async def test_queue_and_version_share_the_browser_allowance(self):
        clock = 0
        sent = []
        line = FairQueue(1)

        @asynccontextmanager
        async def wait(*args):
            nonlocal clock
            clock += 15
            yield

        def exchange(request):
            nonlocal clock
            if request.method == "GET":
                clock += 8
                return httpx.Response(
                    200, json={"conversation_contract_version": 999}
                )
            sent.append(
                (
                    request.extensions["timeout"]["read"],
                    request.headers.get("X-Depositar-Remaining-Ms"),
                )
            )
            return httpx.Response(
                200,
                json={"status": "none", "sentences": [], "revision": "b" * 40},
            )

        request = OverviewRequest(
            query="水質",
            place="near:65000100",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        upstream = Upstream(SETTINGS)
        factory = httpx.AsyncClient
        with (
            patch.object(line, "claim", wait),
            patch.object(private, "monotonic", lambda: clock),
            patch.object(private, "read_secret", return_value=KEY),
            patch.object(
                httpx,
                "AsyncClient",
                side_effect=lambda **options: factory(
                    transport=httpx.MockTransport(exchange), **options
                ),
            ),
        ):
            reply = await self.summarize(self.pending(request), upstream, line)
        self.assertEqual(200, reply.status_code)
        self.assertEqual([(29, "29000")], sent)

    async def test_less_than_a_millisecond_left_sends_nothing(self):
        upstream = Upstream(SETTINGS)
        with (
            patch.object(private, "monotonic", return_value=0),
            patch.object(private, "read_secret", return_value=KEY),
            patch.object(httpx.AsyncClient, "stream") as sent,
            self.assertRaises(UpstreamError),
        ):
            left = private.READ_MARGIN_SECONDS + 0.0005
            await upstream._exchange("/v1/turn", {}, 1, left)
        sent.assert_not_called()

    async def test_busy_overview_keeps_the_request_for_a_retry(self):
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = self.pending(request)
        upstream = OverviewUpstream(None)
        line = FairQueue(1, waiting=0)
        async with line.claim("other"):
            event = OverviewEvent("r", "s", 1)
            busy = await self.summarize(session, upstream, line, event)
            self.assertEqual("busy", event.outcome)
        self.assertEqual(429, busy.status_code)
        self.assertIs(request, session.overview)
        self.assertEqual([], upstream.overviews)
        done = await self.summarize(session, upstream, line)
        self.assertEqual(200, done.status_code)
        self.assertIsNone(session.overview)

    async def test_the_record_of_a_summary_has_its_time_with_the_wait(self):
        session = self.pending(
            OverviewRequest(
                query="找氣候資料",
                catalog_manifest_sha256="b" * 64,
                dataset_ids=IDS[:2],
            )
        )
        state = {"request_id": "r", "owner": None, "access": Mock()}
        request = Mock(
            headers={"authorization": "Bearer " + "a" * 43},
            scope={"state": state},
        )
        line, events, clock = FairQueue(1), Mock(), 10
        overviews = overview.Overviews(
            OverviewUpstream(None), line, Mock(), Mock(), events
        )
        store = Mock(read=AsyncMock(return_value=session))
        payload = overview.UserOverview(version=1)
        with patch.object(overview, "monotonic", lambda: clock):
            async with line.claim("other"):
                asked = asyncio.create_task(
                    overviews.summarize(request, session, payload, store)
                )
                await asyncio.sleep(0)
                clock += 1.25
            await asked
        (event,) = events.submit.call_args.args
        self.assertEqual("shown", event.outcome)
        self.assertEqual(1250, event.fields(False)["duration_ms"])

    async def test_overviews_alternate_between_source_networks(self):
        def pending():
            return Session(
                0,
                version=1,
                overview=OverviewRequest(
                    query="找氣候資料",
                    catalog_manifest_sha256="b" * 64,
                    dataset_ids=IDS[:2],
                ),
                overview_version=1,
                previous_dataset_ids=tuple(IDS[:2]),
            )

        upstream = OverviewUpstream(None)
        line = FairQueue(1, waiting=4, wait_seconds=5)
        sessions = {name: pending() for name in ("a", "b", "c")}

        def ask(name, network):
            return self.summarize(
                sessions[name],
                upstream,
                line,
                client=name * 64,
                network=network * 64,
            )

        async with line.claim("running"):
            waiting = asyncio.create_task(ask("a", "n"))
            await asyncio.sleep(0)
            # The same network already waits: refuse at once, keep the
            # request for a retry, and let another network wait instead.
            refused = await ask("b", "n")
            self.assertEqual(429, refused.status_code)
            self.assertIsNotNone(sessions["b"].overview)
            other = asyncio.create_task(ask("c", "m"))
            await asyncio.sleep(0)
            self.assertEqual(2, len(line._line))
        self.assertEqual(200, (await waiting).status_code)
        self.assertEqual(200, (await other).status_code)
        self.assertEqual(2, len(upstream.overviews))

    async def test_overview_the_api_did_not_admit_is_kept_for_a_retry(self):
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = self.pending(request)
        upstream = OverviewUpstream(None)
        upstream.overview_error = UpstreamError(429, 5)
        first = OverviewEvent("r", "s", 1)
        busy = await self.summarize(session, upstream, FairQueue(1), first)
        self.assertEqual("busy", first.outcome)
        self.assertEqual(429, busy.status_code)
        self.assertEqual("busy", busy.data["error"]["code"])
        self.assertEqual("5", busy.headers["Retry-After"])
        self.assertIs(request, session.overview)
        upstream.overview_error = None
        second = OverviewEvent("r2", "s", 1)
        done = await self.summarize(session, upstream, FairQueue(1), second)
        self.assertEqual("shown", second.outcome)
        self.assertEqual(200, done.status_code)
        self.assertIsNone(session.overview)

    async def test_refused_overview_cannot_restore_into_a_consumed_newer_turn(
        self,
    ):
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = self.pending(request)
        upstream = OverviewUpstream(None)
        upstream.gate = asyncio.Event()
        upstream.overview_error = UpstreamError(429)
        pending = asyncio.create_task(
            self.summarize(session, upstream, FairQueue(1))
        )
        await asyncio.sleep(0)
        self.assertIsNone(session.overview)
        # A new turn committed and another task has already taken its request.
        session.version = session.overview_version = 2
        upstream.gate.set()
        self.assertEqual(429, (await pending).status_code)
        self.assertIsNone(session.overview)


if __name__ == "__main__":
    unittest.main()
