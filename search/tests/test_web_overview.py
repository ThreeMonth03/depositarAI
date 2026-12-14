"""The website summarizes only the latest turn's relevant datasets, once."""

import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx

from search.api.conversation import overview
from search.api.conversation.app import create_app as create_api
from search.api.conversation.contract import (
    MESSAGES,
    EffectiveOverviewRequest,
    OverviewRequest,
    OverviewResponse,
    TurnResponse,
)
from search.api.retrieval.schemas import (
    CatalogCondition,
    Conditions,
    ExtensionCondition,
    FormatCondition,
    TimeRange,
)
from search.api.shared.admission import FairQueue
from search.api.shared.config import Settings
from search.reranker.contract import rank_scores
from search.tests.asgi_client import ASGITestClient
from search.tests.fixtures import (
    IDS,
    KEY,
    ConversationFixture,
    ConversationHTTPFixture,
    condition_document,
    include,
)
from search.tests.web_support import ORIGIN, SETTINGS, FakeUpstream
from search.web.app import create_app, problem
from search.web.sessions import Session, Sessions
from search.web.turn import admitted_overview
from search.web.upstream import Upstream, UpstreamError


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
        self.plan.update(topic="土地利用", formats=include("CSV"))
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
                    "sentences": [
                        {
                            "text": self.title
                            + " 包含 CSV 檔，記錄 25 個池塘的"
                            "土地利用類別與景觀指標。",
                            "sources": [1],
                        }
                    ]
                }
            ),
        }

    async def call(self, operation, payload, timeout):
        if operation == "conversation_overview":
            self.calls.append((operation, payload, timeout))
            return overview.generate(payload, self.planner, self.settings)
        value = await super().call(operation, payload, timeout)
        if operation == "retrieve":
            for row, document in zip(value["results"], self.documents):
                row.update(document)
            self.bundle = SimpleNamespace(
                documents=value["results"][:2],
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
    def test_rejected_land_use_draft_falls_back_to_confirmed_csv_card(self):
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
                with patch(
                    "search.web.upstream.httpx.AsyncClient",
                    side_effect=lambda **options: async_client(
                        transport=transport, **options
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
                    backend.plan.update(action="refine", topic=None)
                    followup = client.post(
                        "/api/turn",
                        json={"query": "只要 CSV", "version": 1},
                        headers=headers,
                    )
                    self.assertEqual(200, followup.status_code, followup.text)
                    with (
                        patch.object(
                            overview,
                            "sealed_bundle",
                            return_value=backend.bundle,
                        ),
                        patch.object(
                            overview, "catalog_languages", return_value={}
                        ),
                        self.assertLogs(overview.LOGGER, level="INFO") as logs,
                    ):
                        reply = client.post(
                            "/api/overview",
                            json={"version": 2},
                            headers=headers,
                        )
        self.assertEqual(200, reply.status_code, reply.text)
        validation = json.loads(logs.records[0].getMessage())
        self.assertEqual(
            {"unsupported_content": 1}, validation["removed_by_reason"]
        )
        title = backend.title.removesuffix(" (2026)")
        self.assertEqual(
            {
                "status": "ok",
                "sentences": [
                    {
                        "text": f"資料集〈{title}〉提供 CSV、TXT、XLSX、ZIP。",
                        "sources": [1],
                    }
                ],
            },
            reply.json()["overview"],
        )
        operation, payload, _ = backend.calls[-1]
        self.assertEqual("conversation_overview", operation)
        self.assertEqual(IDS[:2], payload["dataset_ids"])
        self.assertEqual([1], payload["confirmed_sources"])
        intent = json.loads(backend.planner.generate.call_args.args[1])[
            "request"
        ]
        self.assertEqual("土地利用", intent["topic"])
        self.assertEqual("只要 CSV", intent["latest_message"])
        self.assertEqual(["CSV"], intent["conditions"]["formats"]["include"])
        backend.planner.generate.assert_called_once()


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

    async def overview(self, payload, **_options):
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

    def set_result(self, topic, conditions=None, **changes):
        state = self.result.state.model_copy(update={"topic": topic})
        search = self.result.search.model_copy(
            update={"applied_conditions": conditions}
        )
        self.upstream.result = self.result.model_copy(
            update={
                "state": state,
                "search": search,
                "plan": self.result.plan.model_copy(
                    update={"action": "refine", "topic": None}
                ),
                **changes,
            }
        )

    def test_refinement_and_correction_use_the_applied_conditions(self):
        self.set_result("河川底泥")
        self.assertEqual(
            200, self.turn(query="找河川底泥，前一輪私人備註").status_code
        )
        formats = FormatCondition(include=["CSV"])
        for version, query, year in (
            (1, "只要 CSV,從 2020 年開始", "2020"),
            (2, "更正,改成 2024 年開始", "2024"),
        ):
            with self.subTest(query=query):
                time = TimeRange(start=f"{year}-01-01", end=None)
                self.set_result(
                    "河川底泥", Conditions(time=time, formats=formats)
                )
                self.assertEqual(200, self.turn(version, query).status_code)
                self.assertEqual(200, self.overview(version + 1).status_code)
                self.assertEqual(
                    {
                        "topic": "河川底泥",
                        "latest_message": query,
                        "conditions": {
                            "time": time.model_dump(),
                            "formats": formats.model_dump(),
                            "place": None,
                            "extensions": None,
                        },
                    },
                    self.upstream.overviews[-1]["effective_request"],
                )

    def test_clarification_uses_the_latest_message_and_committed_topic(self):
        self.set_result("河川底泥")
        self.assertEqual(200, self.turn().status_code)
        self.set_result("河川底泥", followup_notice="仍顯示目前的搜尋結果。")
        self.assertEqual(200, self.turn(1, "第二個").status_code)
        self.assertEqual(200, self.overview(2).status_code)
        payload = self.upstream.overviews[-1]
        self.assertEqual("河川底泥", payload["query"])
        self.assertEqual(
            {
                "topic": "河川底泥",
                "latest_message": "第二個",
            },
            payload["effective_request"],
        )

    def test_switch_and_withdrawal_only_forward_the_new_topic_and_conditions(
        self,
    ):
        formats = FormatCondition(include=["CSV"])
        self.set_result("moth census")
        self.assertEqual(
            200, self.turn(query="Find the moth census").status_code
        )
        for version, message, topic, withdrawn in (
            (
                1,
                "Drop the moth census, give me bird banding CSV",
                "bird banding",
                "moth census",
            ),
            (2, "改找候鳥環誌", "候鳥環誌", "bird banding"),
            (
                3,
                "候鳥環誌不用了，改找珊瑚礁。檔案有幾筆資料？",
                "珊瑚礁",
                "候鳥環誌",
            ),
        ):
            with self.subTest(message=message):
                self.set_result(topic, Conditions(formats=formats))
                self.assertEqual(200, self.turn(version, message).status_code)
                self.assertEqual(200, self.overview(version + 1).status_code)
                payload = self.upstream.overviews[-1]
                self.assertEqual(topic, payload["query"])
                self.assertEqual(
                    {
                        "topic": topic,
                        "conditions": Conditions(formats=formats).model_dump(),
                    },
                    payload["effective_request"],
                )
                self.assertNotIn(withdrawn, str(payload))

    def test_exact_serialized_budget_with_six_condition_groups(self):
        applied = Conditions(
            publisher=CatalogCondition(include=["海洋"]),
            data_type=CatalogCondition(include=["觀測"]),
            language=CatalogCondition(include=["中文"]),
            time=TimeRange(start="2024-01-01", end=None),
            formats=FormatCondition(include=["CSV"]),
            extensions=ExtensionCondition(include=["csv.gz"]),
        )
        topic = '底泥"\\' * 8
        self.set_result(topic, applied)
        self.assertEqual(200, self.turn().status_code)
        payloads = []

        def capture(request):
            payloads.append(request.content.decode())
            return httpx.Response(
                200, json=self.upstream.sentences.model_dump()
            )

        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            key.write_text(KEY + "\n")
            key.chmod(0o600)
            upstream = Upstream(replace(SETTINGS, key_file=key))
            client = httpx.AsyncClient
            transport = httpx.MockTransport(capture)
            with (
                patch.object(self.upstream, "overview", upstream.overview),
                patch(
                    "search.web.upstream.httpx.AsyncClient",
                    side_effect=lambda **options: client(
                        transport=transport, **options
                    ),
                ),
            ):
                self.assert_overview_wire_sizes(topic, applied, payloads)

    def assert_overview_wire_sizes(self, topic, applied, payloads):
        intent = {
            "topic": topic,
            "latest_message": "",
            "conditions": applied.model_dump(),
        }
        base_size = len(
            json.dumps(intent, ensure_ascii=False, separators=(",", ":"))
        )
        for version, size in enumerate((511, 512, 513), 1):
            with self.subTest(size=size):
                message = "更" * (size - base_size)
                self.assertTrue(message)
                self.assertEqual(200, self.turn(version, message).status_code)
                reply = self.overview(version + 1)
                self.assertEqual(200, reply.status_code, reply.text)
                raw = payloads[-1].split('"effective_request":', 1)[1]
                _, end = json.JSONDecoder().raw_decode(raw)
                self.assertEqual(min(size, 512), end)
                bounded = EffectiveOverviewRequest.model_validate_json(
                    raw[:end]
                )
                self.assertEqual(topic, bounded.topic)
                self.assertEqual(applied, bounded.conditions)
                self.assertEqual(
                    message if size < 513 else message[:-1],
                    bounded.latest_message,
                )
        intent["latest_message"] = message
        with self.assertRaisesRegex(ValueError, "exceeds 512 chars"):
            EffectiveOverviewRequest.model_validate(intent)

    def test_topic_too_long_for_structured_request_uses_full_legacy_query(
        self,
    ):
        topic = '水質"' * 165
        self.set_result(topic)
        self.assertEqual(200, self.turn().status_code)
        self.assertEqual(200, self.turn(1, "CSV only").status_code)
        self.assertEqual(200, self.overview(2).status_code)
        payload = self.upstream.overviews[-1]
        self.assertEqual(topic, payload["query"])
        self.assertNotIn("effective_request", payload)

    def test_record_followup_preserves_the_previous_overview(self):
        self.set_result("河川底泥")
        self.assertEqual(200, self.turn(query="找河川底泥").status_code)
        self.set_result(
            "河川底泥",
            reason="catalog_metadata",
            plan=None,
            search=None,
        )
        self.assertEqual(200, self.turn(1, "第一筆的格式是什麼？").status_code)
        self.assertEqual(409, self.overview(2).status_code)
        self.assertEqual(200, self.overview(1).status_code)
        payload = self.upstream.overviews[-1]
        self.assertEqual("找河川底泥", payload["query"])
        self.assertNotIn("effective_request", payload)

    def test_file_followup_preserves_the_original_overview_input(self):
        self.set_result("河川底泥")
        self.assertEqual(200, self.turn(query="找河川底泥").status_code)
        self.set_result(
            "河川底泥", followup_notice=MESSAGES["file_contents_unavailable"]
        )
        self.assertEqual(200, self.turn(1, "檔案有幾筆資料？").status_code)
        self.assertEqual(200, self.overview(2).status_code)
        payload = self.upstream.overviews[-1]
        self.assertEqual("河川底泥", payload["query"])
        self.assertNotIn("effective_request", payload)

    def test_only_the_latest_turn_version_can_be_summarized(self):
        self.turn()
        self.turn(version=1, query="改成 2024 年")
        for version in (1, 3, 0):
            with self.subTest(version=version):
                code = 409 if version else 422
                self.assertEqual(code, self.overview(version).status_code)
        self.assertEqual(200, self.overview(2).status_code)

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
