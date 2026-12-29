"""Check when a summary can run beside a search and how it retries."""

import asyncio
import unittest
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from depositarai.api.conversation import app as conversation_app
from depositarai.api.conversation.app import create_app
from depositarai.api.conversation.overview.reply import OverviewEngine
from depositarai.api.conversation.wire.public_replies import (
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.shared.admission import Busy, FairQueue
from depositarai.api.shared.config import Settings
from tests.api.conversation.fixtures.boundary import AdmissionCase
from tests.support.dataset_fixtures import IDS, ConversationFixture


def test_unavailable_overview_keeps_reply_and_retry_hint():
    reply = OverviewResponse(
        status="unavailable",
        sentences=[],
        revision="a" * 40,
        timing_ms={"total": 0},
    )
    response = conversation_app._respond(reply, {})
    assert response.status_code == 503
    assert response.data["status"] == "unavailable"
    assert response.headers["Retry-After"] == "2"


class SharedSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_summary_yields_only_to_searches(self):
        line = FairQueue(1)
        backend = ConversationFixture()
        settings = Settings("a" * 40, "b" * 64, Path("/"), Path("/"))
        engine = OverviewEngine(settings, backend, turns=line)
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )

        async def search():
            async with line.claim("search"):
                self.fail("the probe still holds the slot")

        async with line.priority(4):
            reply = await engine.overview(request, "test")
            self.assertEqual("ok", reply.status)
            self.assertEqual(1, len(backend.calls))
            waiting = asyncio.create_task(search())
            await asyncio.sleep(0)
            try:
                with self.assertRaises(Busy):
                    await engine.overview(request, "test")
                self.assertEqual(1, len(backend.calls))
            finally:
                waiting.cancel()
                with suppress(asyncio.CancelledError):
                    await waiting
            reply = await engine.overview(request, "test")
            self.assertEqual("ok", reply.status)
            self.assertEqual(2, len(backend.calls))


class WorkflowAdmissionHTTPTests(AdmissionCase):
    async def test_shared_summary_yields_to_a_running_search(self):
        self.line._average = 12
        async with self.line.claim("search"):
            response = await self.overview()
        self.assertEqual(429, response.status_code)
        self.assertEqual("busy", response.json()["error"]["code"])
        self.assertEqual("12", response.headers["Retry-After"])
        self.assertNotIn("conversation_overview", self.started)
        self.assertEqual(200, (await self.overview()).status_code)
        self.assertEqual(1, self.started.count("conversation_overview"))

    async def test_summary_runs_during_a_search_when_capacity_allows(self):
        for address, turns, answers in (
            ("https://other.test", 1, 1),
            ("", 2, 1),
            ("", 1, 2),
        ):
            with self.subTest(address, turns=turns, answers=answers):
                settings = replace(
                    self.settings, turn_slots=turns, answer_slots=answers
                )
                with patch.dict(
                    "os.environ", {"SEARCH_API_SUMMARY_ADDRESS": address}
                ):
                    app = create_app(settings, self.backend, queue=self.line)
                async with (
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://testserver",
                        headers=self.client.headers,
                    ) as client,
                    self.line.claim("search"),
                ):
                    response = await self.overview(client)
                self.assertEqual(200, response.status_code)
        self.assertEqual(3, self.started.count("conversation_overview"))
