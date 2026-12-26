"""Check conversation HTTP health, validation and admission."""

import asyncio
from unittest.mock import patch

from depositarai.api.conversation.context import TURN_DEADLINE_S
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.model_slots import model_network
from depositarai.transport.version import CONVERSATION_CONTRACT_VERSION
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import KEY


class ConversationHTTPTests(ConversationHTTPCase):
    def test_liveness_does_not_run_backend_and_ready_requires_auth(self):
        self.assertEqual(200, self.client.get("/healthz").status_code)
        self.assertEqual(401, self.client.get("/readyz").status_code)
        self.assertEqual([], self.backend.calls)

    def test_ready_is_cached_and_version_binds_source_and_catalog(self):
        headers = {"Authorization": "Bearer " + KEY}
        for _ in range(2):
            result = self.client.get("/readyz", headers=headers)
            self.assertEqual(200, result.status_code)
            self.assertEqual(5, result.json()["documents"])
            self.assertIs(result.json()["reranker_ready"], True)
        self.assertEqual([("ready", {}, 25)], self.backend.calls)
        version = self.client.get("/v1/version", headers=headers).json()
        self.assertEqual(self.settings.revision, version["revision"])
        self.assertEqual(
            self.settings.manifest_sha256, version["catalog_manifest_sha256"]
        )
        self.assertFalse(version["persistent_memory"])
        self.assertFalse(version["free_text_search_answers"])
        self.assertEqual(
            CONVERSATION_CONTRACT_VERSION,
            version["conversation_contract_version"],
        )

    def test_readiness_has_no_visitor_network(self):
        networks = []
        call = self.backend.call

        async def probe(operation, payload, timeout):
            networks.append(model_network.get())
            return await call(operation, payload, timeout)

        with patch.object(self.backend, "call", probe):
            headers = {"Authorization": "Bearer " + KEY}
            result = self.client.get("/readyz", headers=headers)
        self.assertEqual(200, result.status_code)
        self.assertEqual([None], networks)

    def test_ready_failure_does_not_echo_or_become_cached_success(self):
        self.backend.fail = "ready"
        headers = {"Authorization": "Bearer " + KEY}
        failed = self.client.get("/readyz", headers=headers)
        self.assertEqual(503, failed.status_code)
        self.assertNotIn("private error", failed.text)
        self.assertNotIn(KEY, failed.text)
        self.backend.fail = None
        self.assertEqual(
            200, self.client.get("/readyz", headers=headers).status_code
        )
        self.assertEqual(2, len(self.backend.calls))

    def test_authentication_and_invalid_payload(self):
        self.assertEqual(
            self.client.post("/v1/turn", json={"query": "氣候"}).status_code,
            401,
        )
        self.assertEqual(self.send(top_k=True).status_code, 422)
        self.assertEqual(self.send(model="other").status_code, 422)
        self.assertFalse(self.backend.calls)

    def test_oversized_and_duplicate_json_rejected(self):
        for raw, expected in (
            (b"x" * (16 * 1024 + 1), 413),
            (b'{"query":"a","query":"b"}', 400),
        ):
            response = self.client.post(
                "/v1/turn",
                content=raw,
                headers={
                    "Authorization": "Bearer " + KEY,
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(response.status_code, expected)

    def test_diagnostic_cannot_overflow_into_plain_search(self):
        async def run():
            engine = ConversationEngine(self.settings, self.backend)
            async with engine.slots.claim():
                with self.assertRaises(Busy):
                    await engine.turn(
                        TurnRequest(query="氣候"), "test", require_slot=True
                    )
            self.assertEqual([], self.backend.calls)

        asyncio.run(run())

    def test_global_admission(self):
        async def run():
            engine = ConversationEngine(self.settings, self.backend)
            engine.search.plain_slots.used = engine.search.plain_slots.capacity
            async with engine.slots.claim():
                with (
                    self.assertRaises(Busy),
                    self.assertLogs(
                        "depositarai.api.conversation", level="WARNING"
                    ),
                ):
                    await engine.turn(TurnRequest(query="氣候"), "test")
            self.assertEqual(engine.slots.used, 0)

        asyncio.run(run())

    def test_turn_deadline_counts_from_arrival_including_its_wait(self):
        deadlines = []
        original = asyncio.timeout_at

        def recorded(when):
            deadlines.append(when)
            return original(when)

        async def run():
            engine = ConversationEngine(self.settings, self.backend)
            loop = asyncio.get_running_loop()
            async with engine.slots.claim("a" * 64):
                arrived = loop.time()
                task = asyncio.create_task(
                    engine.turn(TurnRequest(query="氣候"), "wait", "b" * 64)
                )
                await asyncio.sleep(0.05)
            result = await asyncio.wait_for(task, 2)
            return arrived, result

        with patch(
            "depositarai.api.conversation.engine.asyncio.timeout_at", recorded
        ):
            arrived, result = asyncio.run(run())
        self.assertEqual("ok", result.status)
        self.assertGreaterEqual(result.timing_ms["queue"], 40)
        self.assertLess(deadlines[0] - arrived, TURN_DEADLINE_S + 0.04)

    def test_scope_latest_query_not_silently_truncated(self):
        query = "最新" * 256
        self.send(query=query, state={"topic": "a" * 256})
        self.assertEqual(self.backend.calls[0][1]["query"], query)
