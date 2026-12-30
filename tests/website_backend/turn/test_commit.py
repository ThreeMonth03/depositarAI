"""Check how a turn commits state or preserves the previous search."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.website_backend.upstream import UpstreamError
from tests.support.dataset_fixtures import formats

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_a_message_without_search_terms_can_be_corrected(self):
        for text in ("…", "？！", "🌊" * 512):
            with self.subTest(text=text[:1]):
                reply = self.turn(query=text)
                self.assertEqual(422, reply.status_code)
                self.assertEqual(
                    "invalid_request", reply.json()["error"]["code"]
                )
        hidden = self.turn(query="河川\u2060水質")
        self.assertEqual(422, hidden.status_code)
        self.assertEqual(
            "invisible_characters", hidden.json()["error"]["code"]
        )
        self.assertEqual([], self.upstream.calls)
        reply = self.turn(query="🌊 河川水質")
        self.assertEqual(200, reply.status_code)
        self.assertEqual(1, reply.json()["version"])

    def test_success_commits_state_and_server_clock(self):
        response = self.turn(top_k=20)
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["version"], 1)
        self.assertEqual(value["context_used"]["timezone"], "Asia/Taipei")
        self.assertNotIn("plan", value["result"])
        self.assertNotIn("revision", value["result"])
        self.assertNotIn("X-BFF-Revision", response.headers)
        self.assertEqual(
            self.store.get(self.token).state.formats.model_dump(),
            formats(["CSV"]),
        )
        self.turn(query="改為 PDF", version=1)
        self.assertEqual(self.upstream.calls[-1]["state"]["topic"], "氣候")
        self.assertEqual(self.upstream.calls[0]["top_k"], 20)
        self.assertEqual(self.upstream.calls[-1]["top_k"], 5)
        self.assertNotIn("messages", self.upstream.calls[-1])

    def test_off_topic_after_search_does_not_repeat_the_cards(self):
        from tests.support.web_fixture import Backend

        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            Backend(),
        )

        async def run(payload: dict[str, Any], *_keys: Any):
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        query = "請用目前的主題幫我想一個咖啡店名"
        forged = self.turn(query=query, previous_search={"query": "颱風路徑"})
        self.assertEqual(422, forged.status_code)
        with patch.object(self.upstream, "turn", side_effect=run) as upstream:
            first = self.turn(query="颱風路徑")
            self.assertEqual(200, first.status_code, first.text)
            repeated = self.turn(query=query, version=1)
            self.assertEqual(200, repeated.status_code, repeated.text)
        self.assertNotIn("previous_search", upstream.call_args_list[0].args[0])
        self.assertIn("previous_search", upstream.call_args_list[1].args[0])
        value = repeated.json()
        self.assertEqual(2, value["version"])
        self.assertEqual("rejected", value["result"]["status"])
        self.assertIsNone(value["result"]["search"])
        self.assertNotIn("followup_notice", value["result"])
        self.assertEqual("颱風路徑", self.store.get(self.token).state.topic)
        self.turn(query="找降雨資料", version=2).raise_for_status()
        self.assertEqual(
            "颱風路徑", self.upstream.calls[-1]["previous_search"]["query"]
        )

    def test_error_does_not_advance_or_poison_state(self):
        self.upstream.error = UpstreamError()
        self.assertEqual(self.turn().status_code, 503)
        item = self.store.get(self.token)
        self.assertEqual(item.version, 0)
        self.assertFalse(item.busy)
        self.assertEqual(item.state.topic, "")

    def test_degraded_turn_counts_but_keeps_state_and_overview(self):
        self.assertEqual(self.turn().status_code, 200)
        committed = self.store.get(self.token).state.model_dump()
        self.upstream.status = "degraded"
        response = self.turn(query="只要 CSV", version=1)
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["version"], 2)
        self.assertEqual(value["result"]["status"], "degraded")
        self.assertIsNone(value["result"]["search"]["applied_conditions"])
        self.assertNotIn("ranking", value["result"]["search"])
        item = self.store.get(self.token)
        self.assertEqual(item.state.model_dump(), committed)
        # No AI overview follows a plain search.
        self.assertIsNone(item.overview)
        overview = self.client.post(
            "/api/overview", json={"version": 2}, headers=self.headers
        )
        self.assertEqual(overview.status_code, 409)
        self.upstream.status = "ok"
        self.turn(query="2024", version=2)
        self.assertEqual(self.upstream.calls[-1]["state"], committed)

    def test_rejection_does_not_change_state(self):
        self.upstream.status = "rejected"
        self.turn()
        item = self.store.get(self.token)
        self.assertEqual(item.state.topic, "")
        self.assertEqual(item.version, 1)
