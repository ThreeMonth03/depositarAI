"""Check the time budget and withdrawal checks for recovered replies."""

import asyncio
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.admission import ConcurrencyLimit
from depositarai.api.shared.config import Settings
from depositarai.http_server.app_events import TurnEvent
from depositarai.trace.worker import TraceSink
from depositarai.website_backend import upstream as api
from depositarai.website_backend.app import create_app
from depositarai.website_backend.session_status import _can_replay
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.turn import _turn
from depositarai.website_backend.upstream import Upstream
from depositarai.website_backend.user_turn import user_turn
from tests.support.dataset_fixtures import (
    ConversationFixture,
    browse_bundle,
    in_memory,
)
from tests.support.web_support import ORIGIN, SETTINGS

from .fixtures import AdmissionFixture


class WebAdmissionTests(AdmissionFixture):
    async def test_private_calls_share_the_turn_budget(self):
        clock = 10
        limits = []
        result = TurnResponse(
            status="ok",
            reason="catalog_count",
            message="1 dataset",
            state=SearchState(),
            revision="b" * 40,
        )

        def handle(request: httpx.Request):
            nonlocal clock
            if request.method == "POST":
                clock += post_seconds
                return httpx.Response(200, json=result.model_dump())
            clock += 2
            return httpx.Response(
                200,
                json={
                    "conversation_contract_version": 999,
                    "catalog_manifest_sha256": "b" * 64,
                    "eligibility": {"sha256": "c" * 64},
                },
            )

        factory = httpx.AsyncClient

        def private_client(**kwargs):
            limits.append(kwargs["timeout"].read)
            return factory(transport=httpx.MockTransport(handle), **kwargs)

        attempt = {"X-Search-Turn": "v2:0:" + "a" * 32}
        client = self.website(
            create_app(SETTINGS, Upstream(SETTINGS), self.store)
        )
        with (
            patch.object(asyncio, "to_thread", in_memory),
            patch.object(api, "monotonic", lambda: clock),
            patch.object(api, "read_secret", return_value="1" * 64),
            patch.object(api.httpx, "AsyncClient", side_effect=private_client),
        ):
            for duration, last_check in ((118, [2]), (121, [])):
                post_seconds = duration
                limits.clear()
                token = self.store.create()
                reply = await client.post(
                    "/api/turn",
                    json={"query": "氣候", "version": 0, "locale": "en"},
                    headers={
                        "Origin": ORIGIN,
                        "Authorization": "Bearer " + token,
                        **attempt,
                    },
                )
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertEqual([5, 122, *last_check], limits)
                saved = self.store.get(token).saved_reply
                self.assertEqual(bool(last_check), bool(saved.count_snapshot))

    async def test_recovered_count_pages_check_unseen_withdrawals(self):
        backend = ConversationFixture()
        backend.plan = {"kind": "count", "topic": None}
        engine = ConversationEngine(
            Settings("a" * 40, "b" * 64, Path("catalog"), Path("key")),
            backend,
        )

        async def answer(payload, *_args, **_options):
            request = (
                ConditionEditRequest if "edit" in payload else TurnRequest
            ).model_validate(payload)
            return await engine.turn(request, "test")

        initial = ("b" * 64, "c" * 64)
        changed = (initial[0], "d" * 64)
        token = self.store.create()
        request = SimpleNamespace(
            scope={
                "state": {
                    "access": SimpleNamespace(network=None),
                    "owner": None,
                }
            },
            headers={"authorization": "Bearer " + token},
        )
        trace = SearchTrace(SETTINGS, TraceSink(None, SETTINGS.trace_limits))
        slots = ConcurrencyLimit(1)

        async def send(version, **data):
            request.headers["X-Search-Turn"] = f"{version}:" + "a" * 32
            response = await _turn(
                user_turn({"version": version, "top_k": 1, **data}),
                request,
                self.upstream,
                self.store,
                self.store,
                slots,
                trace,
                "a" * 40,
                TurnEvent("request", "session", data.get("query")),
            )
            self.assertEqual(200, response.status_code, response.data)
            return response.data["result"]

        with (
            patch.object(asyncio, "to_thread", in_memory),
            patch.object(self.upstream, "turn", answer),
            patch.object(
                self.upstream, "catalog_snapshot", return_value=initial
            ) as snapshot,
            patch(
                "depositarai.api.conversation.execute.browse.sealed_bundle",
                return_value=browse_bundle(),
            ),
        ):
            for version, data in enumerate(
                (
                    {"query": "How many datasets?"},
                    {"edit": {"op": "repeat"}},
                    {"edit": {"op": "restore", "version": 2}},
                )
            ):
                snapshot.return_value = initial
                result = await send(version, **data)
                self.assertNotIn("count_version", result)
                self.assertNotIn("count_selection", result)
                self.assertEqual(1, len(result["search"]["cards"]))
                self.assertIn("5", result["followup_notice"])
                saved = self.store.get(token).saved_reply
                self.assertTrue(await _can_replay(saved, self.upstream))
                snapshot.return_value = changed
                self.assertFalse(await _can_replay(saved, self.upstream))
                saved.count_snapshot = None
                self.assertFalse(await _can_replay(saved, self.upstream))

    async def test_recovery_checks_the_catalog_on_both_sides(self):
        initial = ("b" * 64, "c" * 64)
        changed = (initial[0], "d" * 64)
        count = TurnResponse(
            status="ok",
            reason="catalog_count",
            message="1 dataset matches: format CSV.",
            state=SearchState(),
            revision="b" * 40,
        )
        # The reply of an agent doesn't name the datasets that it has seen.
        found = {
            "agent": "helper",
            "title": {"zh": "幫手", "en": "Helper"},
            "displays": [{"kind": "list", "items": [{"text": "Rain"}]}],
        }
        agent = TurnResponse(
            status="ok",
            reason="agent_answer",
            message="Look at this one.",
            state=SearchState(),
            revision="b" * 40,
            answer=found,
        )
        states = (
            (initial, initial, True),
            (initial, changed, False),
            (changed, initial, False),
            (None, initial, False),
        )
        for result, (after, later, kept) in product((count, agent), states):
            with self.subTest(reason=result.reason, after=after, later=later):
                # The API is away for the first lookup.
                snapshots = (initial, after, None, later)
                waits = after == initial
                await self.recover(result, snapshots, waits, kept)

    async def recover(self, result, snapshots, waits, kept):
        token = self.store.create()
        attempt = {"X-Search-Turn": "0:" + "a" * 32}
        with (
            patch.object(
                self.upstream, "catalog_snapshot", side_effect=snapshots
            ),
            patch.object(self.upstream, "turn", return_value=result),
        ):
            saved = await self.turn(token, **attempt)
            self.assertEqual(200, saved.status_code, saved.text)
            headers = {
                "Origin": ORIGIN,
                "Authorization": "Bearer " + token,
                **attempt,
            }
            waiting = await self.client.get("/api/session", headers=headers)
            self.assertEqual(429 if waits else 200, waiting.status_code)
            recovered = await self.client.get("/api/session", headers=headers)
        self.assertEqual(
            saved.json() if kept else {"status": "committed", "version": 1},
            recovered.json(),
        )
