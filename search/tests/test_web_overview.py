"""The website summarizes only the latest turn's relevant datasets, once."""

import asyncio
import unittest
from unittest.mock import patch

from search.api.conversation.contract import (
    OverviewRequest,
    OverviewResponse,
    TurnResponse,
)
from search.api.shared.admission import FairQueue
from search.reranker.contract import rank_scores
from search.tests.asgi_client import ASGITestClient
from search.tests.fixtures import (
    IDS,
    ConversationFixture,
    ConversationHTTPFixture,
)
from search.tests.web_support import ORIGIN, SETTINGS, FakeUpstream
from search.web.app import create_app, problem
from search.web.sessions import Session, Sessions
from search.web.turn import admitted_overview
from search.web.upstream import UpstreamError


class ScoredFixture(ConversationFixture):
    """The first two of five results reach the relevance floor."""

    async def call(self, operation, payload, timeout):
        if operation == "rerank":
            return rank_scores(
                [5.0 - i if i < 2 else -9.0 - i for i in range(5)]
            )
        return await super().call(operation, payload, timeout)


class OverviewUpstream(FakeUpstream):
    def __init__(self, result):
        super().__init__()
        self.result, self.overviews = result, []
        self.overview_error, self.gate = None, None
        self.sentences = OverviewResponse(
            status="ok",
            sentences=[{"text": "氣候觀測涵蓋 2020 年。", "sources": [1, 2]}],
            revision="b" * 40,
        )

    async def turn(self, payload, _client=None, _network=None, _session=None):
        self.calls.append(payload)
        return self.result

    async def overview(self, payload):
        self.overviews.append(payload)
        if self.gate is not None:
            await self.gate.wait()
        if self.overview_error:
            raise self.overview_error
        return self.sentences


class WebOverviewTests(unittest.TestCase):
    def setUp(self):
        api = ConversationHTTPFixture(self, ScoredFixture())
        turn = api.turn()
        self.assertEqual(200, turn.status_code, turn.text)
        self.result = TurnResponse.model_validate(turn.json())
        self.assertEqual(2, self.result.search.relevant_count)
        self.upstream = OverviewUpstream(self.result)
        self.store = Sessions()
        self.client = ASGITestClient(
            create_app(SETTINGS, self.upstream, self.store),
            raise_app_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.headers = {"Origin": ORIGIN}
        self.token = self.client.post(
            "/api/session", json={}, headers=self.headers
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token

    def turn(self, version=0, query="找氣候資料"):
        return self.client.post(
            "/api/turn",
            json={"query": query, "version": version},
            headers=self.headers,
        )

    def overview(self, version=1, headers=None):
        return self.client.post(
            "/api/overview",
            json={"version": version},
            headers=headers or self.headers,
        )

    def test_latest_turn_relevant_cards_are_summarized_once(self):
        self.assertEqual(200, self.turn().status_code)
        response = self.overview()
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(
            {
                "version": 1,
                "overview": {
                    "status": "ok",
                    "sentences": [
                        {"text": "氣候觀測涵蓋 2020 年。", "sources": [1, 2]}
                    ],
                },
            },
            response.json(),
        )
        cards = self.result.search.cards
        self.assertEqual(
            [
                {
                    "query": "找氣候資料",
                    "catalog_manifest_sha256": "b" * 64,
                    # Only the relevant prefix, in card order.
                    "dataset_ids": [cards[0].dataset_id, cards[1].dataset_id],
                }
            ],
            self.upstream.overviews,
        )
        again = self.overview()
        self.assertEqual(409, again.status_code)
        self.assertEqual("overview_unavailable", again.json()["error"]["code"])
        self.assertEqual(1, len(self.upstream.overviews))
        self.assertEqual(1, self.store.get(self.token).version)

    def test_only_the_latest_turn_version_can_be_summarized(self):
        self.turn()
        self.turn(version=1, query="改成 2024 年")
        for version in (1, 3, 0):
            with self.subTest(version=version):
                code = 409 if version else 422
                self.assertEqual(code, self.overview(version).status_code)
        self.assertEqual(200, self.overview(2).status_code)

    def test_overview_keeps_the_user_text_when_choice_resolves_to_a_query(
        self,
    ):
        def resolve_choice(_session, data):
            data["query"] = "氣候觀測"

        with patch("search.web.turn._choice_reply", resolve_choice):
            self.assertEqual(200, self.turn(query="第二個").status_code)
        self.assertEqual(200, self.overview().status_code)
        [request] = self.upstream.overviews
        self.assertEqual("第二個", request["original_query"])
        self.assertEqual("氣候觀測", request["query"])

    def test_turns_without_relevant_results_have_no_overview(self):
        for change in (
            {"relevant_count": 0},
            {"relevant_count": None},
        ):
            with self.subTest(change=change):
                self.upstream.result = self.result.model_copy(
                    update={
                        "search": self.result.search.model_copy(update=change)
                    }
                )
                version = self.store.get(self.token).version
                self.assertEqual(200, self.turn(version).status_code)
                self.assertEqual(409, self.overview(version + 1).status_code)
        self.upstream.result = self.result.model_copy(update={"search": None})
        self.assertEqual(200, self.turn(2).status_code)
        self.assertEqual(409, self.overview(3).status_code)
        self.assertEqual([], self.upstream.overviews)

    def test_other_sessions_or_missing_tokens_cannot_summarize(self):
        self.turn()
        other = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        for headers, code in (
            ({"Origin": ORIGIN, "Authorization": "Bearer " + other}, 409),
            ({"Origin": ORIGIN}, 401),
            ({**self.headers, "Origin": ORIGIN + ".evil"}, 403),
        ):
            with self.subTest(code=code):
                self.assertEqual(
                    code, self.overview(headers=headers).status_code
                )
        self.assertEqual([], self.upstream.overviews)

    def test_upstream_failure_is_reported_and_not_retried(self):
        self.turn()
        self.upstream.overview_error = UpstreamError()
        failed = self.overview()
        self.assertEqual(503, failed.status_code)
        self.assertEqual(
            "upstream_unavailable", failed.json()["error"]["code"]
        )
        self.assertEqual(409, self.overview().status_code)
        # The search session itself continues.
        self.assertEqual(200, self.turn(1, "改成 2024 年").status_code)

    def test_unavailable_or_empty_overviews_have_distinct_results(self):
        self.turn()
        self.upstream.sentences = OverviewResponse(
            status="none", sentences=[], revision="b" * 40
        )
        response = self.overview()
        self.assertEqual(200, response.status_code)
        self.assertEqual("none", response.json()["overview"]["status"])
        self.turn(1)
        self.upstream.sentences = OverviewResponse(
            status="unavailable", sentences=[], revision="b" * 40
        )
        self.assertEqual(503, self.overview(2).status_code)


class BusyOverviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_busy_overview_keeps_the_request_for_a_retry(self):
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=[IDS[0]],
        )
        session = Session(0, version=1, overview=request, overview_version=1)
        upstream = OverviewUpstream(None)
        line = FairQueue(1, waiting=0)
        async with line.claim("other"):
            busy = await admitted_overview(session, 1, upstream, line, problem)
        self.assertEqual(429, busy.status_code)
        self.assertIs(request, session.overview)
        self.assertEqual([], upstream.overviews)
        done = await admitted_overview(session, 1, upstream, line, problem)
        self.assertEqual(200, done.status_code)
        self.assertIsNone(session.overview)

    async def test_overviews_alternate_between_source_networks(self):
        def pending():
            return Session(
                0,
                version=1,
                overview=OverviewRequest(
                    query="找氣候資料",
                    catalog_manifest_sha256="b" * 64,
                    dataset_ids=[IDS[0]],
                ),
                overview_version=1,
            )

        upstream = OverviewUpstream(None)
        line = FairQueue(1, waiting=4, wait_seconds=5)
        sessions = {name: pending() for name in ("a", "b", "c")}

        def ask(name, network):
            return admitted_overview(
                sessions[name],
                1,
                upstream,
                line,
                problem,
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
            dataset_ids=[IDS[0]],
        )
        session = Session(0, version=1, overview=request, overview_version=1)
        upstream = OverviewUpstream(None)
        upstream.overview_error = UpstreamError(429, 5)
        busy = await admitted_overview(
            session, 1, upstream, FairQueue(1), problem
        )
        self.assertEqual(429, busy.status_code)
        self.assertEqual("busy", busy.data["error"]["code"])
        self.assertEqual("5", busy.headers["Retry-After"])
        self.assertIs(request, session.overview)
        upstream.overview_error = None
        done = await admitted_overview(
            session, 1, upstream, FairQueue(1), problem
        )
        self.assertEqual(200, done.status_code)
        self.assertIsNone(session.overview)

    async def test_refused_overview_cannot_restore_into_a_consumed_newer_turn(
        self,
    ):
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=[IDS[0]],
        )
        session = Session(0, version=1, overview=request, overview_version=1)
        upstream = OverviewUpstream(None)
        upstream.gate = asyncio.Event()
        upstream.overview_error = UpstreamError(429)
        pending = asyncio.create_task(
            admitted_overview(session, 1, upstream, FairQueue(1), problem)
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
