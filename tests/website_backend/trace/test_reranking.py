"""Check the replay data included at each response size and model version."""

import json
import logging
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.conversation.wire.turn_replies import (
    MAX_TURN_RESPONSE_BYTES,
)
from depositarai.api.retrieval.relevance import CALIBRATED_RELEVANCE_FLOOR
from depositarai.api.shared.admission import MAX_REPLAY_BYTES
from depositarai.api.shared.config import Settings
from depositarai.api.shared.rerank_replay import rebuild_replay
from depositarai.api.shared.stages import MAX_STAGE_BYTES
from depositarai.reranker.contract import (
    MODEL_ID,
    MODEL_REVISION,
    MODEL_SHA256,
    PROMPT_SHA256,
    rank_scores,
    validate_request,
)
from depositarai.serialization import canonical_json
from depositarai.trace.contract import validate_event
from depositarai.website_backend.upstream import Upstream
from tests.support.dataset_fixtures import KEY
from tests.support.private_files import private_text

from .fixtures import (
    EngineUpstream,
    LargeReplayBackend,
    ReplayHTTPBridge,
    TraceFixture,
)


class ConsentedWebsiteTests(TraceFixture):
    def test_bilingual_rerank_requests_replay_from_private_trace(self):
        upstream = EngineUpstream(rerank_enabled=True)
        upstream.backend.english = {
            "topic_en": ["climate", "unused retrieval wording"]
        }
        original = upstream.backend.call
        recorded, documents = [], []

        def cpu_rank(payload):
            query, passages = validate_request(payload)
            return rank_scores(
                [
                    5.0
                    if query == "climate"
                    else CALIBRATED_RELEVANCE_FLOOR - 1 - i
                    for i in range(len(passages))
                ]
            )

        async def scored(operation, payload, timeout):
            if operation == "rerank":
                response = cpu_rank(payload)
                recorded.append((payload, response))
                return {
                    **response,
                    "_reranker_digests": [MODEL_SHA256, PROMPT_SHA256],
                }
            value = await original(operation, payload, timeout)
            if operation == "retrieve":
                value["results"][0].update(
                    title="Climate observations",
                    tags=["climate"],
                    notes="Monthly data.",
                )
                documents[:] = value["results"]
            return value

        upstream.backend.call = scored
        client = self.start(upstream)
        _, headers = self.session(client)
        records = self.record_debug_logs()
        response = self.turn(
            client, headers, query="2024 氣候 CSV sentinel-q", top_k=2
        )
        logging.getLogger("depositarai.website_backend").debug(
            "capture-control"
        )
        self.assertEqual(response.status_code, 200, response.text)
        # Neither the query, the plan nor a score reaches ordinary logs.
        logged = "\n".join(records.messages)
        self.assertIn("capture-control", logged)
        for secret in ("sentinel-q", "new_search", "5.0", "rerank_score"):
            self.assertNotIn(secret, logged)
        result = response.json()["result"]
        self.assertNotIn("plan", result)
        self.assertNotIn("rerank_scores", result["search"])
        self.assertNotIn("rerank_replay", result["search"])
        self.assertEqual(1, result["search"]["relevant_count"])
        self.assertEqual("ok", result["status"])
        self.assertNotIn("revision", result)
        self.assertNotIn("catalog_manifest_sha256", result["search"])
        self.assertNotIn("filter_scope", result["search"])
        event = validate_event(self.sink.events[0])
        search = event["output"]["search"]
        scores = [card["rerank_score"] for card in search["cards"]]
        self.assertEqual(5.0, scores[0])
        self.assertTrue(
            all(score < CALIBRATED_RELEVANCE_FLOOR for score in scores[1:])
        )
        self.assertEqual(1, search["relevant_count"])
        self.assertEqual("new_search", event["execution"]["plan"]["action"])
        self.assertNotIn("reranker_scores", event["unavailable_trace"])
        self.assertNotIn("reranker_replay", event["unavailable_trace"])
        self.assertNotIn("reranker_complete_order", event["unavailable_trace"])
        replay = search["rerank_replay"]
        bundle = SimpleNamespace(
            bundle_id="1" * 64,
            manifest_sha256="b" * 64,
            documents=documents,
            condition_metadata={row["dataset_id"]: {} for row in documents},
        )
        self.assertEqual(MODEL_ID, replay["model_id"])
        self.assertEqual(MODEL_REVISION, replay["model_revision"])
        self.assertEqual(MODEL_SHA256, replay["model_sha256"])
        self.assertEqual(PROMPT_SHA256, replay["prompt_sha256"])
        self.assertEqual(
            "release-111111111111-bbbbbbbbbbbb", replay["release_id"]
        )
        self.assertEqual("b" * 40, replay["release_revision"])
        self.assertEqual(
            {"climate", "氣候 氣候 sentinel-q"},
            {entry["text"] for entry in replay["queries"]},
        )
        self.assertNotIn("unused retrieval wording", json.dumps(event))
        displayed = [card["dataset_id"] for card in search["cards"]]
        inputs, requests = rebuild_replay(
            replay, displayed, bundle, "b" * 40, stages=event["stages"]
        )
        self.assertGreater(len(inputs), len(displayed))
        self.assertEqual(
            recorded,
            [(payload, cpu_rank(payload)) for payload in requests],
        )

    def test_older_reranker_ranks_without_replay_evidence(self):
        client = self.start(EngineUpstream(rerank_enabled=True))
        _, headers = self.session(client)
        response = self.turn(client, headers)
        self.assertEqual(200, response.status_code, response.text)
        event = self.sink.events[0]
        search = event["output"]["search"]
        self.assertEqual("applied", search["rerank_status"])
        self.assertIsNone(search["rerank_replay"])
        self.assertIn("reranker_replay", event["unavailable_trace"])

    def test_near_limit_twenty_cards_keep_search_and_omit_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            key = private_text(Path(directory) / "key", KEY + "\n")
            source = LargeReplayBackend()
            source.plan["roles"] = {"2024": "include", "CSV": "include"}
            api = create_api(
                Settings(
                    "b" * 40,
                    "b" * 64,
                    Path("/catalog") / ("sha256-" + "1" * 64),
                    key,
                    rerank_enabled=True,
                ),
                source,
            )
            client = self.start(
                settings=replace(self.settings, key_file=key),
                upstream=Upstream(replace(self.settings, key_file=key)),
            )
            bridge = ReplayHTTPBridge(api)
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                self._check_replay_response_sizes(client, source, bridge)

    def _check_replay_response_sizes(self, client, source, bridge):
        _, headers = self.session(client, capture=False)
        self.assertEqual(200, self.turn(client, headers, top_k=20).status_code)
        plain_size, plain_headers, plain_payload = bridge.last
        self._assert_no_replay_headers(plain_headers)
        self.assertIsNone(bridge.replay_reply)

        source.format_padding = MAX_TURN_RESPONSE_BYTES - plain_size - 700
        _, headers = self.session(client)
        response = self.turn(client, headers, top_k=20)
        near_size, near_headers, _ = bridge.last
        self.assertLess(MAX_TURN_RESPONSE_BYTES - 1024, near_size)
        self.assertEqual(200, response.status_code)
        self.assertLessEqual(near_size, MAX_TURN_RESPONSE_BYTES)
        self.assertEqual(20, len(response.json()["result"]["search"]["cards"]))
        self._assert_no_replay_headers(near_headers)
        self.assertIsNone(bridge.replay_reply)
        event = self.sink.events[-1]
        self.assertIsNone(event["output"]["search"]["rerank_replay"])
        self.assertIn("reranker_replay", event["unavailable_trace"])
        self.assertIsNone(event["stages"])
        self.assertIn("stage_observations", event["unavailable_trace"])

        source.format_padding = 0
        _, headers = self.session(client)
        self.assertEqual(200, self.turn(client, headers, top_k=20).status_code)
        tagged_size, tagged_headers, tagged_payload = bridge.last
        self.assertEqual(plain_payload.keys(), tagged_payload.keys())
        self.assertIsNotNone(bridge.stage_reply)
        self.assertLess(
            tagged_size - plain_size, MAX_STAGE_BYTES + MAX_REPLAY_BYTES
        )
        self.assertEqual("executed", bridge.stage_reply["status"]["rerank"])
        self._assert_no_replay_headers(tagged_headers)
        replay = self.sink.events[-1]["output"]["search"]["rerank_replay"]
        self.assertEqual(bridge.replay_reply, replay)
        self.assertEqual(20, len(replay["inputs"]))
        self.assertGreater(len(canonical_json(replay)), 1024)
        self.assertLessEqual(len(canonical_json(replay)), MAX_REPLAY_BYTES)
        _, headers = self.session(client)
        with patch(
            "depositarai.website_backend.upstream.MAX_REPLAY_BYTES",
            len(canonical_json(replay)),
        ):
            self.turn(client, headers, top_k=20).raise_for_status()
        self.assertEqual(
            bridge.replay_reply,
            self.sink.events[-1]["output"]["search"]["rerank_replay"],
        )
        self._check_replay_field_limits(client, bridge)

    def _assert_no_replay_headers(self, headers):
        self.assertFalse(
            any(name.startswith("x-search-rerank-replay") for name in headers)
        )

    def _check_replay_field_limits(self, client, bridge):
        for module, api_sends_replay in (
            ("depositarai.api.conversation.app", False),
            ("depositarai.website_backend.upstream", True),
        ):
            with self.subTest(module=module):
                _, headers = self.session(client)
                with patch(f"{module}.MAX_REPLAY_BYTES", 1024):
                    reply = self.turn(client, headers, top_k=20)
                self.assertEqual(200, reply.status_code)
                self.assertEqual(
                    api_sends_replay, bridge.replay_reply is not None
                )
                event = self.sink.events[-1]
                self.assertIsNone(event["output"]["search"]["rerank_replay"])
                self.assertIn("reranker_replay", event["unavailable_trace"])
