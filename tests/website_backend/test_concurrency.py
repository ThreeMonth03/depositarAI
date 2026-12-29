"""Check literal searches and cancellation of a running turn."""

import asyncio
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.api.shared.config import Settings
from depositarai.website_backend.app import create_app
from depositarai.website_backend.interactions import (
    CardInteraction,
    interaction_proofs,
    record_interaction,
)
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.turn import _settle
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from tests.support.dataset_fixtures import IDS, ConversationFixture, in_memory
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream


class WebConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_literal_search_filters_and_opens_a_card(self):
        store = Sessions()
        token = store.create()
        session = store.get(token)
        backend = ConversationFixture()
        settings = Settings(
            "a" * 40,
            "b" * 64,
            Path("/catalog"),
            Path("/unused"),
            literal_search=True,
        )
        engine = ConversationEngine(settings, backend)
        call = backend.call

        async def catalog_only(operation, payload, timeout):
            assert operation in {"retrieve", "condition_states"}
            return await call(operation, payload, timeout)

        backend.call = catalog_only
        context = {
            "reference_time": "2026-09-18T00:00:00Z",
            "timezone": "Asia/Taipei",
        }

        async def turn(**body):
            payload = user_turn({"version": session.version, **body})
            request = upstream_turn(payload, session, store, context)
            result = await engine.turn(request, "test")
            self.assertEqual(result.status, "ok")
            _settle(session, result, request)
            self.assertIsNone(session.overview)
            return result

        with patch.object(asyncio, "to_thread", in_memory):
            first = await turn(query="氣候")
            self.assertTrue(first.log_without_question)
            csv = await turn(
                edit={
                    "op": "add",
                    "value": {
                        "group": "formats_include",
                        "mode": "any",
                        "values": ["CSV"],
                    },
                },
            )
            self.assertEqual(csv.state.formats.include, ["CSV"])
            self.assertFalse(csv.log_without_question)
            year = await turn(
                edit={
                    "op": "add",
                    "value": {
                        "group": "time",
                        "start_year": 2022,
                        "end_year": 2022,
                    },
                },
            )
            self.assertEqual(year.state.topic, "氣候")
            self.assertEqual(year.state.time.start, "2022-01-01")
            self.assertEqual(year.state.formats.include, ["CSV"])
            card = year.search.cards[0]
            self.assertEqual(card.dataset_id, IDS[1])
            self.assertIn("氣候", card.title)
            proofs = interaction_proofs(session, year.model_dump())
            click = CardInteraction(
                version=session.version,
                action="result_click",
                rank=1,
                dataset_id=card.dataset_id,
                proof=proofs["cards"][0],
            )
            await record_interaction(None, store, token, None, click, "test")
            new = await turn(query="CSV only")
            self.assertEqual(new.state, SearchState(topic="CSV only"))
        self.assertEqual(
            [
                body["query"]
                for op, body, _ in backend.calls
                if op == "retrieve"
            ],
            ["氣候", "氣候", "氣候", "CSV only"],
        )

    async def test_cancelled_turn_releases_session_and_its_place(self):
        store, upstream = Sessions(), FakeUpstream()
        entered, release = asyncio.Event(), asyncio.Event()
        original_turn = upstream.turn

        async def blocked_turn(
            payload: dict[str, Any],
            client: str | None = None,
            network: str | None = None,
            session: ScoreCacheSessionKey | None = None,
        ):
            entered.set()
            await release.wait()
            return await original_turn(payload, client, network, session)

        upstream.turn = blocked_turn
        token = store.create()
        app = create_app(SETTINGS, upstream, store)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            headers = {"Origin": ORIGIN, "Authorization": "Bearer " + token}
            payload = {"query": "氣候", "version": 0}
            task = asyncio.create_task(
                client.post("/api/turn", json=payload, headers=headers)
            )
            try:
                await asyncio.wait_for(entered.wait(), 2)
                busy = await client.post(
                    "/api/turn", json=payload, headers=headers
                )
                self.assertEqual(busy.status_code, 429)
                self.assertEqual(busy.json()["error"]["code"], "session_busy")
                self.assertTrue(store.get(token).busy)
                bad_token = await client.post(
                    "/api/turn",
                    json=payload,
                    headers={**headers, "Authorization": "Bearer invalid"},
                )
                self.assertEqual(
                    bad_token.json()["error"]["code"], "session_required"
                )
                bad_timezone = await client.post(
                    "/api/turn",
                    json={**payload, "timezone": "invalid"},
                    headers=headers,
                )
                self.assertEqual(bad_timezone.status_code, 422)
                self.assertEqual(
                    bad_timezone.json()["error"]["code"], "invalid_timezone"
                )
                other_store = Sessions()
                other_token = other_store.create()
                other_app = create_app(SETTINGS, FakeUpstream(), other_store)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=other_app),
                    base_url="http://testserver",
                ) as other:
                    independent = await other.post(
                        "/api/turn",
                        json=payload,
                        headers={
                            **headers,
                            "Authorization": "Bearer " + other_token,
                        },
                    )
                self.assertEqual(independent.status_code, 200)
                self.assertEqual(other_store.get(other_token).version, 1)
                self.assertEqual(store.get(token).version, 0)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertFalse(store.get(token).busy)
            self.assertEqual(store.get(token).version, 0)
            release.set()
            response = await client.post(
                "/api/turn", json=payload, headers=headers
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(store.get(token).version, 1)
