"""Check the shared deadline and the summary of a confirmed record."""

import asyncio
import tempfile
import unittest
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.wire.public_replies import (
    OVERVIEW_COUNTS_HEADER,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import FairQueue
from depositarai.api.shared.config import Settings
from depositarai.api.shared.middleware import BoundaryMiddleware
from depositarai.http_server.app_events import AppEventSink
from depositarai.http_server.responses import json_response
from depositarai.website_backend import upstream as private
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.upstream import Upstream
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    IDS,
    KEY,
    ConversationFixture,
    in_memory,
)
from tests.support.private_files import private_text
from tests.support.web_support import ORIGIN, SETTINGS

from .land_use import LandUseFixture


class OverviewRoundTripTests(unittest.TestCase):
    def test_late_planner_and_plain_search_share_the_website_end(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        key = private_text(Path(temporary) / "key", KEY + "\n")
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
            key = private_text(Path(temporary) / "key", KEY + "\n")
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
