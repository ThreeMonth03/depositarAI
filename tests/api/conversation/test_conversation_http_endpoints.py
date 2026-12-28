"""Check conversation HTTP health, validation and admission."""

import asyncio
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.model_slots import model_network
from depositarai.transport.version import CONVERSATION_CONTRACT_VERSION
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import KEY


class ConversationHTTPTests(ConversationHTTPCase):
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

    def test_turn_requires_authorization(self):
        self.assertEqual(
            self.client.post("/v1/turn", json={"query": "氣候"}).status_code,
            401,
        )
        self.assertFalse(self.backend.calls)

    def test_dataset_check_needs_the_key_and_a_whole_id(self):
        headers = {"Authorization": "Bearer " + KEY}
        known = "00000000-0000-0000-0000-000000000001"
        body = {"dataset_id": known}
        reply = self.client.post("/v1/dataset", json=body)
        self.assertEqual(401, reply.status_code)
        for wrong in ({}, {"dataset_id": "rain"}, {**body, "more": 1}):
            reply = self.client.post(
                "/v1/dataset", json=wrong, headers=headers
            )
            self.assertEqual(422, reply.status_code, wrong)
        # These settings name a catalog that isn't there.
        reply = self.client.post("/v1/dataset", json=body, headers=headers)
        self.assertEqual(503, reply.status_code)
        self.assertEqual(
            {"status": "unavailable", "check": None}, reply.json()
        )
        self.assertIn("retry-after", reply.headers)
        self.assertEqual([], self.backend.calls)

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

    def test_scope_latest_query_not_silently_truncated(self):
        query = "最新" * 256
        self.send(query=query, state={"topic": "a" * 256})
        self.assertEqual(self.backend.calls[0][1]["query"], query)
