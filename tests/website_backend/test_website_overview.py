"""The website summarizes only the latest turn's relevant datasets, once."""

import asyncio
import json
import tempfile
import unittest
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx

from depositarai.api.conversation.app import _respond
from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.overview.sentences import checked_sentences
from depositarai.api.conversation.wire.public_replies import (
    OVERVIEW_COUNTS_HEADER,
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_plan import executed_plan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.schemas import Conditions
from depositarai.api.shared.admission import FairQueue
from depositarai.api.shared.config import Settings
from depositarai.api.shared.middleware import BoundaryMiddleware
from depositarai.http_server.app_events import AppEventSink, OverviewEvent
from depositarai.http_server.responses import json_response
from depositarai.reranker.contract import rank_scores
from depositarai.website_backend import upstream as private
from depositarai.website_backend.app import UserOverview, create_app
from depositarai.website_backend.boundary import problem
from depositarai.website_backend.redis_sessions import RedisSessions
from depositarai.website_backend.sessions import Session, Sessions
from depositarai.website_backend.turn import (
    _commit_results,
    _overview_request,
    queue_overview,
)
from depositarai.website_backend.upstream import (
    Upstream,
    UpstreamError,
    _overview_counts,
)
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    IDS,
    KEY,
    ConversationFixture,
    ConversationHTTPFixture,
    condition_document,
    in_memory,
)
from tests.support.overview_fixtures import dataset, draft
from tests.support.web_support import (
    ORIGIN,
    SETTINGS,
    FakeUpstream,
    plain_search,
)

from .search_replies import full_search_reply


def test_a_follow_up_sends_the_applied_area_with_the_topic():
    search = full_search_reply().search
    assert search is not None
    search.applied_conditions = Conditions(place="near:65000100")
    request = _overview_request(search, "水質", "淡水區附近").model_dump()
    assert request["query"] == "水質"
    assert request["place"] == "near:65000100"


class ScoredFixture(ConversationFixture):
    """The first two of five results reach the relevance floor."""

    async def call(self, operation, payload, timeout):
        if operation == "rerank":
            return rank_scores(
                [5.0 - i if i < 2 else -9.0 - i for i in range(5)]
            )
        return await super().call(operation, payload, timeout)


class LandUseFixture(ScoredFixture):
    title = (
        "Water quality and multi-scale landscape metrics of 25 ponds "
        "in Taoyuan, Taiwan (2026)"
    )

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.plan = {
            "kind": "new_search",
            "topic": "土地利用",
            "roles": {"CSV": "include"},
        }
        self.documents = (
            {
                "dataset_id": IDS[0],
                "title": self.title,
                "notes": (
                    "Water quality and multi-scale landscape metrics of "
                    "25 ponds in Taoyuan, Taiwan using six land-use "
                    "categories."
                ),
                "resource_formats": ["CSV", "TXT", "XLSX", "ZIP"],
            },
            {
                "dataset_id": IDS[1],
                "title": "土地用分區",
                "resource_formats": ["JPEG", "RAR"],
            },
        )
        self.planner = Mock()
        self.planner.generate.return_value = {
            "status": "ok",
            "model_http_ms": 1.0,
            "visible_output": json.dumps(
                {
                    "datasets": [
                        draft(2, "提供 JPEG 檔，見 https://example.test"),
                        draft(1, "收錄池塘周圍的土地利用類別與景觀指標"),
                    ]
                }
            ),
        }

    async def call(self, operation, payload, timeout):
        if operation == "conversation_overview":
            self.calls.append((operation, payload, timeout))
            return await asyncio.to_thread(
                overview.generate, payload, self.planner, self.settings
            )
        if operation == "rerank" and len(payload["passages"]) != 5:
            scores = (5.0, 4.0)
            return rank_scores(
                [
                    next(
                        (
                            score
                            for document, score in zip(
                                self.documents, scores, strict=True
                            )
                            if document["title"] in passage
                        ),
                        -11.0,
                    )
                    for passage in payload["passages"]
                ]
            )
        value = await super().call(operation, payload, timeout)
        if operation == "retrieve":
            for row, document in zip(value["results"], self.documents):
                row.update(document)
            self.bundle = SimpleNamespace(
                documents=value["results"][:2],
                by_id={row["dataset_id"]: row for row in value["results"][:2]},
                condition_metadata={
                    IDS[0]: condition_document("2026-01", "2026-10"),
                    IDS[1]: condition_document(),
                },
            )
        if operation == "condition_states":
            for dataset_id, state in zip(
                IDS[:2], ("match", "unknown"), strict=True
            ):
                value["states"][dataset_id] = state
                value["parts"][dataset_id]["formats"] = state
        return value


class OverviewRoundTripTests(unittest.TestCase):
    def test_late_planner_and_plain_search_share_the_website_end(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        key = Path(temporary) / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        backend = ConversationFixture()
        settings = replace(backend.retrieval_settings, key_file=key)
        engine = ConversationEngine(settings, backend)

        async def run(scope, receive, send):
            body = await receive()
            reply = await engine.turn(
                TurnRequest.model_validate_json(body["body"]), "test"
            )
            await json_response(reply.model_dump())(scope, receive, send)

        api = BoundaryMiddleware(run, key, routes={"/v1/turn": "turn"})
        transport = httpx.ASGITransport(app=api)
        clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now)
        call = backend.call
        ends = {}

        async def spend(operation, payload, timeout):
            ends[operation] = clock.now + timeout
            if operation == "scope":
                clock.now += 20
            if operation == "conversation_plan":
                clock.now += timeout
            return await call(operation, payload, timeout)

        @asynccontextmanager
        async def wait(*args, **kwargs):
            clock.now += 30
            yield

        async def exchange(request):
            if request.method == "GET":
                clock.now += 6
                return httpx.Response(
                    200, json={"conversation_contract_version": 999}
                )
            ends["api"] = (
                clock.now
                + int(
                    request.headers.get("X-Depositar-Remaining-Ms", "120000")
                )
                / 1000
            )
            return await transport.handle_async_request(request)

        async def ask():
            async with private.turn_budget():
                return await upstream.turn({"query": "氣候", "locale": "en"})

        backend.fail = "conversation_plan"
        upstream = Upstream(replace(SETTINGS, key_file=key))
        factory = httpx.AsyncClient
        with ExitStack() as patches:
            for module in (
                "shared.middleware",
                "conversation.engine",
                "conversation.context",
                "conversation.planning",
                "retrieval.search_run",
            ):
                patches.enter_context(
                    patch(f"depositarai.api.{module}.time", clock, create=True)
                )
            patches.enter_context(
                patch.object(asyncio, "to_thread", in_memory)
            )
            patches.enter_context(patch.object(FairQueue, "claim", wait))
            patches.enter_context(patch.object(backend, "call", spend))
            patches.enter_context(
                patch.object(private, "monotonic", clock.monotonic)
            )
            patches.enter_context(
                patch.object(
                    httpx,
                    "AsyncClient",
                    side_effect=lambda **options: factory(
                        transport=httpx.MockTransport(exchange), **options
                    ),
                )
            )
            reply = asyncio.run(ask())
        self.assertEqual("degraded", reply.status)
        self.assertEqual(122, ends["api"])
        self.assertEqual(112, ends["conversation_plan"])
        self.assertEqual(122, ends["retrieve"])
        self.assertLessEqual(max(ends.values()), 125)

    def test_land_use_summary_states_the_confirmed_record(self):
        for has_header in (True, False):
            with self.subTest(has_header=has_header):
                self.check_land_use_summary(has_header)

    def check_land_use_summary(self, has_header):
        async def previous_api(response):
            if not has_header:
                response.headers.pop(OVERVIEW_COUNTS_HEADER, None)

        with tempfile.TemporaryDirectory() as temporary:
            key = Path(temporary) / "key"
            key.write_text(KEY + "\n")
            key.chmod(0o600)
            settings = Settings(
                "b" * 40, "b" * 64, key.parent, key, rerank_enabled=True
            )
            backend = LandUseFixture(settings)
            api = create_api(settings, backend)
            web_settings = replace(SETTINGS, key_file=key)
            async_client = httpx.AsyncClient
            app = create_app(web_settings, Upstream(web_settings), Sessions())
            with ASGITestClient(app) as client:
                headers = {"Origin": ORIGIN}
                token = client.post(
                    "/api/session", json={}, headers=headers
                ).json()["token"]
                headers["Authorization"] = "Bearer " + token
                transport = httpx.ASGITransport(app=api)
                with (
                    patch.object(AppEventSink, "submit") as submit,
                    patch.object(
                        httpx,
                        "AsyncClient",
                        side_effect=lambda **options: async_client(
                            transport=transport,
                            event_hooks={"response": [previous_api]},
                            **options,
                        ),
                    ),
                ):
                    turn = client.post(
                        "/api/turn",
                        json={"query": "找土地利用的 CSV 資料", "version": 0},
                        headers=headers,
                    )
                    self.assertEqual(200, turn.status_code, turn.text)
                    cards = turn.json()["result"]["search"]["cards"]
                    self.assertEqual(
                        [(IDS[0], "match"), (IDS[1], "unknown")],
                        [
                            (card["dataset_id"], card["condition_status"])
                            for card in cards[:2]
                        ],
                    )
                    with (
                        patch.object(
                            overview,
                            "sealed_bundle",
                            return_value=backend.bundle,
                        ),
                    ):
                        reply = client.post(
                            "/api/overview",
                            json={"version": 1},
                            headers=headers,
                        )
        self.assertEqual(200, reply.status_code, reply.text)
        rows = [call.args[0].fields(True) for call in submit.call_args_list]
        (summary,) = [r for r in rows if r["event"] == "overview"]
        (search,) = [
            r for r in rows if r["event"] == "turn" and r["turn_version"] == 1
        ]
        self.assertEqual(search["session_id"], summary["session_id"])
        self.assertEqual(1, summary["turn_version"])
        self.assertEqual(reply.headers["X-Request-ID"], summary["request_id"])
        self.assertEqual("shown", summary["outcome"])
        if has_header:
            self.assertEqual(
                {"kept": 1, "metadata_fallback": 1, "invalid_text": 1},
                summary["sentence_counts"],
            )
        else:
            self.assertIsNone(summary["sentence_counts"])
        self.assertNotIn("question_raw", summary)
        self.assertEqual(
            {
                "status": "ok",
                "sentences": [
                    {
                        "text": "〈Water quality and multi-scale landscape "
                        "metrics of 25 ponds in Taoyuan, Taiwan…〉收錄池塘周圍"
                        "的土地利用類別與景觀指標（2026 年 1 月至 10 月，"
                        "CSV、TXT、XLSX）。",
                        "sources": [1],
                    },
                    # A match keeps its place without its explanation.
                    {"text": "〈土地用分區〉（JPEG、RAR）。", "sources": [2]},
                ],
            },
            reply.json()["overview"],
        )
        operation, payload, _ = backend.calls[-1]
        self.assertEqual("conversation_overview", operation)
        self.assertEqual(IDS[:2], payload["dataset_ids"])
        self.assertEqual([1], payload["confirmed_sources"])


class OverviewUpstream(FakeUpstream):
    def __init__(self, result):
        super().__init__()
        self.result, self.overviews, self.options = result, [], []
        self.overview_error, self.gate = None, None
        self.sentences = OverviewResponse(
            status="ok",
            sentences=[{"text": "氣候觀測涵蓋 2020 年。", "sources": [1, 2]}],
            revision="b" * 40,
        )

    async def turn(self, *request, **options):
        await super().turn(*request, **options)
        return self.result

    async def overview(self, payload, *, on_dispatch, **options):
        on_dispatch()
        self.overviews.append(payload)
        self.options.append(options)
        if self.gate is not None:
            await self.gate.wait()
        if self.overview_error:
            raise self.overview_error
        return self.sentences


def test_no_overview_of_a_list_missing_a_requested_filter():
    from depositarai.api.conversation.engine import ConversationEngine
    from depositarai.api.conversation.wire.types import TurnRequest

    settings = Settings(
        "b" * 40, "b" * 64, Path("catalog"), Path("key"), True, 20
    )
    engine = ConversationEngine(settings, ScoredFixture())
    query = "只限宜蘭縣的氣候資料"
    result = asyncio.run(engine.turn(TurnRequest(query="找氣候資料"), "test"))
    search = result.search
    assert search is not None and search.relevant_count
    search.warnings.append("condition_filter_unavailable")
    result.state = result.state.with_place("county:10002")
    search.parsed_conditions.place = "county:10002"
    session = Session(expires=0)
    _commit_results(session, result, query)
    assert session.overview is None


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
        with patch.object(AppEventSink, "submit") as submit:
            again = self.overview()
        submit.assert_not_called()
        self.assertEqual(409, again.status_code)
        self.assertEqual("overview_unavailable", again.json()["error"]["code"])
        self.assertEqual(1, len(self.upstream.overviews))
        self.assertEqual(1, self.store.get(self.token).version)

    def test_a_follow_up_is_summarized_with_the_text_that_ranked_it(self):
        self.turn()
        first = self.result
        topic = first.state.topic
        csv = first.state.updated(
            {"formats": {"include": ["CSV"], "exclude": []}}
        )
        urban = first.state.updated({"topic": "都市氣候"})
        ranked = "高雄 都市氣候"
        for version, (message, state, action, ranking, sent) in enumerate(
            (
                ("只要 CSV", csv, "refine", None, topic),
                ("只看都市的", urban, "refine", None, "都市氣候"),
                ("類似第一筆的", first.state, "refine", None, topic),
                ("高雄的呢", urban, "refine", ranked, ranked),
                # A new search always sends its message.
                (
                    "都市氣候的 CSV",
                    urban,
                    "new_search",
                    None,
                    "都市氣候的 CSV",
                ),
                ("高雄都市氣候", urban, "new_search", ranked, "高雄都市氣候"),
            ),
            1,
        ):
            with self.subTest(message=message):
                self.store.get(self.token).state = first.state
                plan = executed_plan(first.state, state, action)
                self.upstream.result = first.model_copy(
                    update={
                        "state": state,
                        "plan": plan,
                        "ranking_query": ranking,
                    }
                )
                self.assertEqual(200, self.turn(version, message).status_code)
                self.assertEqual(200, self.overview(version + 1).status_code)
                request = self.upstream.overviews[-1]
                self.assertEqual(sent, request["query"])
                self.assertEqual(
                    None if sent == message else message,
                    request.get("submitted_query"),
                )

    def test_a_search_with_a_notice_keeps_the_place_that_it_prefers(self):
        # The notice answers the message, so the summary is about the topic.
        self.turn()
        self.upstream.result = self.result.model_copy(
            update={
                "followup_notice": "本站不提供數值。",
                "ranking_query": "臺北 雨量",
            }
        )
        self.assertEqual(200, self.turn(1, "臺北的雨量是多少").status_code)
        self.assertEqual(200, self.overview(2).status_code)
        self.assertEqual("臺北 雨量", self.upstream.overviews[-1]["query"])

    def test_publisher_cap_keeps_confirmed_sources_and_browser_card_ranks(
        self,
    ):
        search = self.result.search
        search.cards = [
            card.model_copy(
                update={
                    "organization_id": "shared" if i < 3 else f"publisher-{i}",
                    "organization_title": f"Display name {i}",
                    "condition_status": "unknown" if i == 3 else "match",
                }
            )
            for i, card in enumerate(search.cards)
        ]
        search.relevant_count = len(search.cards)
        for version, (locale, query, text) in enumerate(
            (
                ("en", "Find coastal surveys", "Records include CSV."),
                ("zh-TW", "尋找沿岸調查", "調查提供 CSV。"),
            )
        ):
            with self.subTest(locale=locale):
                self.upstream.sentences = OverviewResponse(
                    status="ok",
                    revision="b" * 40,
                    sentences=[{"text": text, "sources": [1, 3, 4]}],
                )
                turn = self.turn(version=version, query=query)
                self.assertEqual(200, turn.status_code)
                self.assertNotIn(
                    "organization_id",
                    turn.json()["result"]["search"]["cards"][0],
                )
                response = self.client.post(
                    "/api/overview",
                    json={"version": version + 1, "locale": locale},
                    headers=self.headers,
                )
                self.assertEqual(200, response.status_code, response.text)
                request = self.upstream.overviews[-1]
                self.assertEqual(
                    [IDS[i] for i in (0, 1, 4, 3)], request["dataset_ids"]
                )
                self.assertEqual([1, 2, 3], request["confirmed_sources"])
                self.assertEqual(
                    [{"text": text, "sources": [1, 4, 5]}],
                    response.json()["overview"]["sentences"],
                )

    def test_publisher_cap_prefers_confirmed_records(self):
        search = self.result.search
        for version, (statuses, expected, confirmed) in enumerate(
            (
                (("unknown", "unknown", "match"), (2, 0), [1]),
                (("unknown", "match", "match"), (1, 2), [1, 2]),
            )
        ):
            with self.subTest(statuses=statuses):
                search.cards = [
                    card.model_copy(
                        update={
                            "organization_id": "shared",
                            "condition_status": status,
                        }
                    )
                    for card, status in zip(
                        search.cards, statuses, strict=False
                    )
                ]
                search.relevant_count = len(search.cards)
                self.upstream.sentences = OverviewResponse(
                    status="ok",
                    revision="b" * 40,
                    sentences=[{"text": "Surveys.", "sources": confirmed}],
                )
                self.assertEqual(
                    200, self.turn(version, "Coastal surveys").status_code
                )
                self.assertEqual(200, self.overview(version + 1).status_code)
                request = self.upstream.overviews[-1]
                self.assertEqual(
                    [IDS[i] for i in expected], request["dataset_ids"]
                )
                self.assertEqual(confirmed, request["confirmed_sources"])

    def test_overview_refills_from_relevant_publishers_after_rank_five(self):
        search = self.result.search
        ids = [*IDS, "00000000-0000-0000-0000-000000000008"]
        search.cards = [
            search.cards[0].model_copy(
                update={
                    "rank": i + 1,
                    "dataset_id": identifier,
                    "organization_id": "shared" if i < 5 else None,
                    "organization_title": "" if i < 5 else f"Catalog {i}",
                }
            )
            for i, identifier in enumerate(ids)
        ]
        search.rerank_scores = None
        for version, (query, count, expected) in enumerate(
            (
                ("Coastal surveys", 8, [1, 2, 6, 7, 8]),
                ("沿岸調查", 6, [1, 2, 6]),
            )
        ):
            with self.subTest(query=query):
                search.relevant_count = count
                self.upstream.sentences = OverviewResponse(
                    status="ok",
                    revision="b" * 40,
                    sentences=[{"text": query + ".", "sources": [3]}],
                )
                self.assertEqual(200, self.turn(version, query).status_code)
                reply = self.overview(version + 1)
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertEqual(
                    [6], reply.json()["overview"]["sentences"][0]["sources"]
                )
                self.assertEqual(
                    [ids[i - 1] for i in expected],
                    self.upstream.overviews[-1]["dataset_ids"],
                )

    def test_folded_copies_come_last_among_relevant_and_weaker_cards(self):
        search = self.result.search
        ids = [*IDS, "00000000-0000-0000-0000-000000000008"]
        search.cards = [
            search.cards[0].model_copy(
                update={
                    "rank": rank,
                    "dataset_id": identifier,
                    "presentation": key and {"duplicate_key": key * 64},
                }
            )
            for rank, (identifier, key) in enumerate(
                zip(ids, ("a", "a", None, "b", "a", "b", None, "c")), 1
            )
        ]
        search.rerank_scores = None
        for version, (relevant, expected) in enumerate(
            (
                (3, (1, 3, 2, 4, 7, 8, 5, 6)),
                (0, (1, 3, 4, 7, 8, 2, 5, 6)),
                (None, (1, 3, 4, 7, 8, 2, 5, 6)),
            )
        ):
            with self.subTest(relevant=relevant):
                search.relevant_count = relevant
                reply = self.turn(version, "Coastal surveys")
                self.assertEqual(200, reply.status_code, reply.text)
                cards = reply.json()["result"]["search"]["cards"]
                self.assertEqual(
                    [ids[rank - 1] for rank in expected],
                    [card["dataset_id"] for card in cards],
                )
                self.assertEqual(
                    [*range(1, 9)], [card["rank"] for card in cards]
                )

    def test_private_publisher_ids_are_negotiated_and_empty_ids_are_omitted(
        self,
    ):
        api = ConversationHTTPFixture(self, ScoredFixture())
        for query, compatible in (
            ("Coastal surveys", False),
            ("沿岸調查", True),
        ):
            with self.subTest(query=query):
                if compatible:
                    api.headers["X-Depositar-Overview-Publishers"] = "1"
                reply = api.turn(query=query)
                self.assertEqual(200, reply.status_code, reply.text)
                raw = reply.json()
                card = raw["search"]["cards"][0]
                self.assertEqual(compatible, "organization_id" in card)
                card["organization_id"] = ""
                decoded = TurnResponse.model_validate(raw).model_dump()
                self.assertNotIn(
                    "organization_id", decoded["search"]["cards"][0]
                )

    def test_only_the_latest_turn_version_can_be_summarized(self):
        self.turn()
        self.turn(version=1, query="改成 2024 年")
        for version in (1, 3, 0):
            with self.subTest(version=version):
                code = 409 if version else 422
                self.assertEqual(code, self.overview(version).status_code)
        self.assertEqual(200, self.overview(2).status_code)

    def test_an_unanswered_file_question_preserves_the_search(self):
        self.turn().raise_for_status()
        self.upstream.result = TurnResponse(
            status="rejected",
            reason="file_contents_unavailable",
            message="The file is unavailable.",
            revision=self.result.revision,
            state=self.result.state,
        )
        self.turn(1, "Show the first row").raise_for_status()
        self.turn(2, "Which one is newest?").raise_for_status()
        self.assertEqual(
            self.upstream.calls[-1]["previous_search"],
            self.result.retrieval_text.model_dump(),
        )

    def test_plain_search_replaces_the_previous_card_order(self):
        self.turn().raise_for_status()
        self.upstream.result = TurnResponse(
            status="degraded",
            message="Plain search",
            search=plain_search(),
            state=self.result.state,
            revision=self.result.revision,
        )
        self.turn(1, "Rain").raise_for_status()
        self.turn(2, "The first one").raise_for_status()
        self.assertFalse(self.upstream.calls[-1].get("previous_dataset_ids"))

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


def test_only_an_explicit_request_passes_the_live_switch(tmp_path):
    mode = tmp_path / "summary"
    settings = replace(SETTINGS, summary_mode_file=mode)
    automatic = UserOverview(version=1)
    clicked = UserOverview(version=1, manual=True)
    request = Mock()
    for value, suppressed in (
        (None, False),
        ("manual", True),
        ("automatic", False),
    ):
        if value is not None:
            mode.write_text(value)
        request.scope = {
            "state": {"summary_on_request": settings.summary_on_request()}
        }
        assert automatic.suppressed(request) == suppressed
        assert not clicked.suppressed(request)


def test_live_switch_preserves_the_offer_for_a_click(tmp_path):
    asyncio.run(_check_switch(tmp_path))


async def _check_switch(tmp_path):
    mode = tmp_path / "summary"
    settings = replace(SETTINGS, summary_mode_file=mode)
    store = Sessions()
    token = store.create()
    upstream = OverviewUpstream(None)
    upstream.result = await FakeUpstream().turn({})
    app = create_app(settings, upstream, store)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN, "Authorization": "Bearer " + token},
    ) as client:
        turn = await client.post(
            "/api/turn", json={"version": 0, "query": "氣候"}
        )
        assert "X-Search-Summary" not in turn.headers
        session = store.get(token)
        session.previous_dataset_ids = tuple(IDS[:2])
        session.overview_version = 1
        session.overview = OverviewRequest(
            query="氣候", catalog_manifest_sha256="b" * 64, dataset_ids=IDS[:2]
        )
        mode.write_text("manual")
        refused = await client.post("/api/overview", json={"version": 1})
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "overview_unavailable"
        assert not upstream.overviews
        assert session.can_overview(1)
        clicked = await client.post(
            "/api/overview", json={"version": 1, "manual": True}
        )
        assert clicked.status_code == 200
        assert len(upstream.overviews) == 1
        assert not session.can_overview(1)
        turn = await client.post(
            "/api/turn", json={"version": 1, "query": "氣候"}
        )
        assert turn.headers["X-Search-Summary"] == "manual"
        mode.write_text("automatic")
        turn = await client.post(
            "/api/turn", json={"version": 2, "query": "氣候"}
        )
        assert "X-Search-Summary" not in turn.headers


class BusyOverviewTests(unittest.IsolatedAsyncioTestCase):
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
            reply = await queue_overview(
                self.pending(request),
                1,
                upstream,
                line,
                problem,
                OverviewEvent("r", "s", 1),
            )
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

    def test_wrong_language_survives_the_header_round_trip(self):
        sentences, counts = checked_sentences(
            [draft(1, "covers 綠島溪流的水溫")],
            [dataset()],
            "water",
            english=True,
        )
        value = OverviewResponse(
            status="ok", sentences=sentences, revision="b" * 40
        )
        value._sentence_counts = counts
        response = _respond(value, {})
        self.assertEqual(
            {"metadata_fallback": 1, "wrong_language": 1},
            _overview_counts(response[OVERVIEW_COUNTS_HEADER]),
        )
        self.assertEqual(
            {
                "status": "ok",
                "sentences": sentences,
                "revision": "b" * 40,
                "timing_ms": {},
            },
            response.data,
        )

    def test_untrusted_or_absent_counts_stay_unknown(self):
        for header in (
            None,
            "broken",
            '{"private":1}',
            '{"kept":true}',
            '{"kept":-1}',
            '{"kept":65536}',
            '{"kept":"text"}',
            '{"kept":1' + " " * 256 + "}",
        ):
            self.assertIsNone(_overview_counts(header))
        self.assertEqual({"kept": 1}, _overview_counts('{"kept":1}'))

    async def test_summary_outcomes_do_not_need_the_new_header(self):
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        for status in ("none", "unavailable"):
            upstream = OverviewUpstream(None)
            upstream.sentences = OverviewResponse(
                status=status, sentences=[], revision="b" * 40
            )
            event = OverviewEvent("r", "s", 1)
            await queue_overview(
                self.pending(request),
                1,
                upstream,
                FairQueue(1),
                problem,
                event,
            )
            self.assertEqual(status, event.outcome)
            self.assertIsNone(event.sentence_counts)

    def pending(self, request, card_ids=None):
        return Session(
            0,
            version=1,
            overview=request,
            overview_version=1,
            previous_dataset_ids=tuple(request.dataset_ids)
            if card_ids is None
            else card_ids,
        )

    async def test_field_is_opt_in_and_follows_the_remapped_rank(self):
        request = OverviewRequest(
            query="Water",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=[IDS[0], IDS[2]],
        )
        upstream = OverviewUpstream(None)
        upstream.sentences = OverviewResponse(
            status="ok",
            revision="b" * 40,
            output_language="en",
            sentences=[
                {
                    "text": "River levels",
                    "sources": [2],
                    "field": "column",
                    "resource_id": IDS[1],
                }
            ],
        )
        for opted_in in (False, True):
            options = {"include_fields": True} if opted_in else {}
            reply = await queue_overview(
                self.pending(request, tuple(IDS[:3])),
                1,
                upstream,
                FairQueue(1),
                problem,
                OverviewEvent("r", "s", 1),
                **options,
            )
            expected = {"text": "River levels", "sources": [3]}
            if opted_in:
                expected.update(field="column", resource_id=IDS[1])
            self.assertEqual([expected], reply.data["overview"]["sentences"])
            self.assertEqual(
                "en" if opted_in else None,
                reply.data["overview"].get("output_language"),
            )

    async def test_missing_or_unrelated_card_ranks_fail_closed(self):
        for query, ids in (("Coastal surveys", ()), ("沿岸調查", (IDS[1],))):
            with self.subTest(query=query):
                request = OverviewRequest(
                    query=query,
                    catalog_manifest_sha256="b" * 64,
                    dataset_ids=[IDS[0]],
                )
                session = self.pending(request, ids)
                upstream = OverviewUpstream(None)
                reply = await queue_overview(
                    session,
                    1,
                    upstream,
                    FairQueue(1),
                    problem,
                    OverviewEvent("r", "s", 1),
                )
                self.assertEqual(409, reply.status_code)
                self.assertEqual([], upstream.overviews)

    async def test_reordered_sources_are_not_cited_under_the_wrong_ranks(self):
        request = OverviewRequest(
            query="Coastal surveys",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = self.pending(request, tuple(reversed(IDS[:2])))
        upstream = OverviewUpstream(None)
        reply = await queue_overview(
            session,
            1,
            upstream,
            FairQueue(1),
            problem,
            OverviewEvent("r", "s", 1),
        )
        self.assertEqual(409, reply.status_code)
        self.assertEqual([], upstream.overviews)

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
            busy = await queue_overview(
                session, 1, upstream, line, problem, event
            )
            self.assertEqual("busy", event.outcome)
        self.assertEqual(429, busy.status_code)
        self.assertIs(request, session.overview)
        self.assertEqual([], upstream.overviews)
        done = await queue_overview(
            session, 1, upstream, line, problem, OverviewEvent("r", "s", 1)
        )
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
                    dataset_ids=IDS[:2],
                ),
                overview_version=1,
                previous_dataset_ids=tuple(IDS[:2]),
            )

        upstream = OverviewUpstream(None)
        line = FairQueue(1, waiting=4, wait_seconds=5)
        sessions = {name: pending() for name in ("a", "b", "c")}

        def ask(name, network):
            return queue_overview(
                sessions[name],
                1,
                upstream,
                line,
                problem,
                OverviewEvent("r", "s", 1),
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
        busy = await queue_overview(
            session,
            1,
            upstream,
            FairQueue(1),
            problem,
            first,
        )
        self.assertEqual("busy", first.outcome)
        self.assertEqual(429, busy.status_code)
        self.assertEqual("busy", busy.data["error"]["code"])
        self.assertEqual("5", busy.headers["Retry-After"])
        self.assertIs(request, session.overview)
        upstream.overview_error = None
        second = OverviewEvent("r2", "s", 1)
        done = await queue_overview(
            session,
            1,
            upstream,
            FairQueue(1),
            problem,
            second,
        )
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
            queue_overview(
                session,
                1,
                upstream,
                FairQueue(1),
                problem,
                OverviewEvent("r", "s", 1),
            )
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
