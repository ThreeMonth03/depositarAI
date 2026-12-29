"""The request and the interface select the language of the summary."""

import asyncio
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx

from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.overview.reply import (
    OverviewEngine,
    _worker_payload,
)
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.shared.config import Settings
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.upstream import Upstream
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import IDS, KEY
from tests.support.overview_fixtures import draft
from tests.support.private_files import private_text
from tests.support.web_support import ORIGIN, SETTINGS
from tests.website_backend.test_website_overview import LandUseFixture


class OverviewLanguageRoundTripTests(unittest.TestCase):
    title = (
        "Water quality and multi-scale landscape metrics of 25 ponds in "
        "Taoyuan, Taiwan…"
    )

    def test_interface_or_submitted_request_selects_the_language(self):
        english = (
            f"“{self.title}” covers land use and landscape metrics around "
            "irrigation ponds (January to October 2026, "
            "CSV, TXT, XLSX)."
        )
        chinese = [
            f"〈{self.title}〉收錄池塘周圍的土地利用類別與景觀指標"
            "（2026 年 1 月至 10 月，CSV、TXT、XLSX）。",
            # Its explanation cannot be shown.
            "〈土地用分區〉（JPEG、RAR）。",
        ]
        for query, locale, language, expected in (
            ("找土地利用的 CSV 資料", "en", "en", [english]),
            ("Land use data in CSV", "zh-TW", "en", [english]),
            ("Land use data in CSV", None, "en", [english]),
            ("找土地利用的 CSV 資料", "zh-TW", "zh-TW", chinese),
        ):
            with self.subTest(query=query, locale=locale):
                payload, reply, prompt = self.round_trip(
                    query, locale, english=language == "en"
                )
                self.assertEqual(language, payload["output_language"])
                self.assertEqual(
                    overview.prompt(english=language == "en"), prompt
                )
                self.assertEqual(
                    {
                        "status": "ok",
                        "output_language": language,
                        "sentences": [
                            {"text": text, "sources": [source]}
                            for source, text in enumerate(expected, 1)
                        ],
                    },
                    reply,
                )

    def test_reply_uses_the_language_sent_to_the_worker(self):
        request = OverviewRequest(
            query="河川",
            submitted_query="river water",
            locale="zh-TW",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:1],
        )
        worker = AsyncMock()
        worker.call.return_value = {
            "status": "ok",
            "sentences": [{"text": "River water.", "sources": [1]}],
        }
        settings = Settings(
            "b" * 40, "b" * 64, Path("catalog"), Path("key"), True, 20
        )
        with patch(
            "depositarai.api.conversation.overview.reply.require_eligible"
        ):
            result = asyncio.run(
                OverviewEngine(settings, worker).overview(request, "test")
            )
        self.assertEqual(
            "en", worker.call.await_args.args[1]["output_language"]
        )
        self.assertEqual("en", result.output_language)

    def test_resolved_topic_keeps_the_submitted_requests_language(self):
        request = OverviewRequest(
            query="土地利用",
            submitted_query="Land use data in CSV",
            locale="zh-TW",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:1],
        )
        self.assertEqual(
            {
                "query": "土地利用",
                "submitted_query": "Land use data in CSV",
                "output_language": "en",
                "catalog_manifest_sha256": "b" * 64,
                "dataset_ids": IDS[:1],
            },
            _worker_payload(request),
        )

    def round_trip(self, query, locale, *, english):
        with TemporaryDirectory() as temporary:
            key = private_text(Path(temporary) / "key", KEY + "\n")
            settings = Settings(
                "b" * 40, "b" * 64, key.parent, key, rerank_enabled=True
            )
            backend = LandUseFixture(settings)
            if query.isascii():
                backend.plan["topic"] = "Land use"
            if english:
                explanation = (
                    "covers land use and landscape metrics around "
                    "irrigation ponds"
                )
                backend.planner.generate.return_value["visible_output"] = (
                    json.dumps({"datasets": [draft(1, explanation)]})
                )
            api = create_api(settings, backend)
            web = replace(SETTINGS, key_file=key)
            async_client = httpx.AsyncClient
            transport = httpx.ASGITransport(app=api)
            with (
                ASGITestClient(
                    create_app(web, Upstream(web), Sessions())
                ) as client,
                patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    side_effect=lambda **options: async_client(
                        transport=transport, **options
                    ),
                ),
            ):
                headers = {"Origin": ORIGIN}
                token = client.post(
                    "/api/session", json={}, headers=headers
                ).json()["token"]
                headers["Authorization"] = "Bearer " + token
                turn = client.post(
                    "/api/turn",
                    json={"query": query, "version": 0},
                    headers=headers,
                )
                self.assertEqual(200, turn.status_code, turn.text)
                with patch.object(
                    overview, "sealed_bundle", return_value=backend.bundle
                ):
                    reply = client.post(
                        "/api/overview",
                        json={"version": 1, "locale": locale},
                        headers={
                            **headers,
                            "Accept": "application/json; depositar-fields=1",
                        },
                    )
        self.assertEqual(200, reply.status_code, reply.text)
        operation, payload, _ = backend.calls[-1]
        self.assertEqual("conversation_overview", operation)
        return (
            payload,
            reply.json()["overview"],
            backend.planner.generate.call_args.args[0],
        )
