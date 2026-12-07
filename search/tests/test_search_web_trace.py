"""Synthetic consent, immutable turn projection and withdrawal races."""

import asyncio
import copy
from dataclasses import replace
from hashlib import sha256
import json
import logging
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from search.api.conversation.app import create_app as create_api
from search.api.conversation.contract import (
    BrowserTurnResponse,
    SearchState,
    TurnPlan,
    TurnRequest,
)
from search.api.conversation.engine import ConversationEngine
from search.api.conversation.overview import checked_sentences
from search.api.shared.config import Settings
from search.api.shared.stages import MAX_STAGE_BYTES, STAGE_TRACE_HEADER
from search.tests.asgi_client import ASGITestClient
from search.tests.fixtures import (
    ConversationFixture,
    KEY,
    PLAN,
    report,
    result,
)
from search.tests.fixtures import formats, include
from search.tests.test_search_web_identity import public_headers
from search.tests.web_support import FakeUpstream, ORIGIN, SETTINGS
from search.trace.contract import NOTICE_VERSION, TRACE_VERSION, validate_event
from search.trace.limits import TraceLimits
from search.reranker.contract import (
    MODEL_ID,
    MODEL_REVISION,
    RELEVANCE_FLOOR,
    rank_scores,
)
from search.trace.store import TraceStore
from search.web.app import create_app
from search.web.sessions import Sessions
from search.web.upstream import (
    MAX_TURN_RESPONSE_BYTES,
    Upstream,
    UpstreamError,
    WebSettings,
)


class MemorySink:
    def __init__(self):
        self.events, self.gaps, self.revoked = [], [], {}
        self.failure = None
        self.deletion = "complete"

    def start(self):
        pass

    def close(self, timeout):
        self.timeout = timeout

    def enqueue(self, event):
        if self.failure:
            raise self.failure
        self.events.append(copy.deepcopy(event))
        return "queued"

    def note_gap(self, test_id, epoch, turn, code):
        self.gaps.append((test_id, epoch, turn, code))

    def revoke(self, test_id, epoch):
        self.revoked[test_id] = epoch
        self.events = [
            event
            for event in self.events
            if event["test_session_id"] != test_id
        ]
        return self.deletion

    def status(self, test_id):
        return {
            "capture_status": "revoked"
            if test_id in self.revoked
            else "queued",
            "deletion_status": self.deletion
            if test_id in self.revoked
            else "none",
        }


def event_plan(sink):
    return sink.events[-1]["execution"]["plan"]


class RecordingHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


class EngineUpstream:
    def __init__(self, *, rerank_enabled=False):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(
            Settings(
                "b" * 40,
                "b" * 64,
                Path("/catalog") / ("sha256-" + "1" * 64),
                Path("/unused"),
                rerank_enabled=rerank_enabled,
            ),
            self.backend,
        )
        self.number = 0

    async def turn(
        self,
        payload,
        _client=None,
        _network=None,
        _session=None,
        *,
        capture_replay=False,
    ):
        self.number += 1
        self.backend.plan = {
            **PLAN,
            "action": "new_search" if self.number == 1 else "refine",
            "topic": "氣候" if self.number == 1 else None,
            "time_op": "set",
            "time": {
                "start": "2024" if self.number == 1 else "2023",
                "end": "2024" if self.number == 1 else "2023",
            },
            "formats": include("CSV") if self.number == 1 else "keep",
        }
        return await self.engine.turn(
            TurnRequest.model_validate(payload),
            f"upstream-{self.number}",
            capture_replay=capture_replay,
        )


class GatedUpstream(FakeUpstream):
    def __init__(self):
        super().__init__()
        self.started, self.release = threading.Event(), threading.Event()

    async def turn(
        self, payload, client=None, network=None, session=None, **options
    ):
        self.started.set()
        await asyncio.to_thread(self.release.wait, 5)
        return await super().turn(payload, client, network, session, **options)


class LargeReplayBackend(ConversationFixture):
    format_padding = 0

    async def call(self, operation, payload, timeout):
        if operation == "rerank":
            return rank_scores([5.0] * len(payload["passages"]))
        if operation != "retrieve":
            return await super().call(operation, payload, timeout)
        found = report(
            payload["query"], count=0, conditions=payload["conditions"]
        )
        width, remainder = divmod(self.format_padding, 4000)
        for index in range(20):
            row = result(1, 1.0 / (1 + index))
            row.update(
                dataset_id=f"00000000-0000-0000-0000-{index + 1:012d}",
                name=f"dataset-{index}",
                title=f"第 {index} 個氣候資料集",
                url=f"https://data.depositar.io/dataset/dataset-{index}",
                resource_formats=[
                    f"format-{j:03d}"
                    + "a" * (width + (index * 200 + j < remainder))
                    for j in range(200)
                ],
            )
            found["results"].append(row)
        return found


class ReplayHTTPBridge:
    def __init__(self, api):
        self.sent_stage_header = []
        self.turn_rankings = []
        self.extra_stage = False
        self.transport = httpx.ASGITransport(app=api)
        self.async_client = httpx.AsyncClient

    async def request(self, request):
        response = await self.transport.handle_async_request(request)
        raw = await response.aread()
        value = response.json()
        self.sent_stage_header.append(request.headers.get(STAGE_TRACE_HEADER))
        self.stage_reply = value.get("stage_trace")
        search = value.get("search")
        if search and search["rerank_scores"] is not None:
            self.turn_rankings.append(
                list(
                    zip(
                        (row["dataset_id"] for row in search["cards"]),
                        search["rerank_scores"],
                        strict=True,
                    )
                )
            )
        self.last = len(raw), response.headers, json.loads(request.content)
        if self.extra_stage:
            return httpx.Response(
                response.status_code, json={**value, "stage_trace": []}
            )
        return response

    def client(self, **options):
        return self.async_client(
            transport=httpx.MockTransport(self.request), **options
        )


class StageBackend(LargeReplayBackend):
    overview_unavailable = False

    async def call(self, operation, payload, timeout):
        if operation == "conversation_plan":
            return {**PLAN, "formats": include("CSV")}
        if operation == "rerank":
            return rank_scores(
                [
                    int(text.split(maxsplit=3)[2]) / 4
                    for text in payload["passages"]
                ]
            )
        if operation != "conversation_overview":
            return await super().call(operation, payload, timeout)
        if self.overview_unavailable:
            return {"status": "unavailable", "sentences": [], "model_ms": 0.0}
        sentences = checked_sentences(
            {
                "sentences": [
                    {"text": "資料集包含 CSV 檔案。", "sources": [1]},
                    {
                        "text": (
                            "聯絡人小王 analyst@example.test "
                            "password=fixture-secret。"
                        ),
                        "sources": [1],
                    },
                ]
            },
            [
                {
                    "number": 1,
                    "title": "資料集包含 CSV 檔案",
                    "formats": ["CSV"],
                    "coverage": {"start": None, "end": None},
                }
            ],
        )
        return {
            "status": "ok" if sentences else "none",
            "sentences": sentences,
            "model_ms": 1.0,
        }


class ConsentedWebsiteTests(unittest.TestCase):
    def setUp(self):
        self.sink, self.sessions = MemorySink(), Sessions()
        self.upstream = FakeUpstream()
        self.settings = replace(SETTINGS, trace_root=Path("/unused-private"))
        self.headers = {"Origin": ORIGIN}

    def start(self, upstream=None, settings=None):
        client = ASGITestClient(
            create_app(
                settings or self.settings,
                upstream or self.upstream,
                self.sessions,
                self.sink,
            ),
            raise_app_exceptions=False,
        )
        self.addCleanup(client.close)
        return client

    def session(self, client, *, capture=True, headers=None):
        response = client.post(
            "/api/session",
            json={"capture": True, "notice_version": NOTICE_VERSION}
            if capture
            else {},
            headers=headers or self.headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        return value, {
            **(headers or self.headers),
            "Authorization": "Bearer " + value["token"],
        }

    def turn(
        self, client, headers, *, version=0, query="氣候2024 CSV", top_k=5
    ):
        return client.post(
            "/api/turn",
            json={"query": query, "version": version, "top_k": top_k},
            headers=headers,
        )

    def test_notice_policy_precedes_choice_and_requires_new_session(self):
        client = self.start()
        policy = client.get("/api/access", headers=self.headers).json()
        self.assertEqual(
            policy["trace_policy"],
            {
                "available": True,
                "notice_version": NOTICE_VERSION,
                "retention_days": 7.0,
            },
        )
        self.assertEqual(self.sessions.items, {})
        for choice in (
            {"capture": True},
            {"capture": 1},
            {"capture": True, "notice_version": "old"},
        ):
            response = client.post(
                "/api/session", json=choice, headers=self.headers
            )
            self.assertEqual(response.status_code, 422)
        default, headers = self.session(client, capture=False)
        self.turn(client, headers, query="unconsented fixture")
        self.assertEqual(self.sink.events, [])
        self.assertNotIn("capture_rerank_inputs", self.upstream.calls[-1])
        self.assertFalse(self.upstream.capture_replay)
        fresh, _ = self.session(client)
        self.assertNotEqual(default["token"], fresh["token"])
        self.assertNotEqual(fresh["token"], fresh["trace"]["test_session_id"])
        self.assertEqual(self.sessions.get(fresh["token"]).state.topic, "")
        self.assertIsNone(default["trace"]["test_session_id"])

    def test_status_read_is_payload_free_and_keeps_owner_and_origin_checks(
        self,
    ):
        client = self.start()
        _, headers = self.session(client)
        self.turn(client, headers)
        response = client.get(
            "/api/session",
            headers={"Authorization": headers["Authorization"]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"trace"})
        self.assertNotIn("氣候", response.text)
        self.assertEqual(client.get("/api/session").status_code, 401)
        self.assertEqual(
            client.get(
                "/api/session",
                headers={**headers, "Origin": "https://evil.example"},
            ).status_code,
            403,
        )
        self.assertEqual(
            client.request(
                "GET", "/api/session", content=b"x", headers=headers
            ).status_code,
            400,
        )

    def test_disabled_operator_configuration_does_not_admit_optin(self):
        client = self.start(settings=SETTINGS)
        response = client.post(
            "/api/session",
            json={"capture": True, "notice_version": NOTICE_VERSION},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.sessions.items, {})
        self.assertEqual(self.sink.events, [])

    def test_two_turns_replay_from_their_executed_plans(self):
        client = self.start(EngineUpstream())
        value, headers = self.session(client)
        self.assertEqual(self.turn(client, headers).status_code, 200)
        self.assertEqual(
            self.turn(
                client, headers, version=1, query="改2023年"
            ).status_code,
            200,
        )
        first, second = [validate_event(value) for value in self.sink.events]
        self.assertEqual(first["state_before"]["topic"], "")
        self.assertEqual(first["state_after"]["time"]["start"], "2024")
        self.assertEqual(second["state_before"], first["state_after"])
        self.assertEqual(second["state_after"]["time"]["start"], "2023")
        self.assertEqual(second["state_after"]["formats"], formats(["CSV"]))
        self.assertEqual(second["input"]["query"], "改2023年")
        for event in (first, second):
            self.assertEqual(TRACE_VERSION, event["trace_version"])
            self.assertEqual("condition_edits", event["execution"]["kind"])
            plan = TurnPlan.model_validate(event["execution"]["plan"])
            replayed = plan.apply(
                SearchState.model_validate(event["state_before"])
            )
            self.assertEqual(event["state_after"], replayed.model_dump())
        edit = second["execution"]["plan"]
        self.assertEqual(
            ("refine", "set", "keep"),
            (edit["action"], edit["time_op"], edit["formats"]),
        )
        search = second["output"]["search"]
        # This fixture's reranker reports an order without scores.
        self.assertIsNone(search["relevant_count"])
        self.assertEqual(
            [None] * len(search["cards"]),
            [card["rerank_score"] for card in search["cards"]],
        )
        self.assertIn("reranker_scores", second["unavailable_trace"])
        self.assertNotIn("executed_plan", second["unavailable_trace"])
        self.assertEqual(search["cards"][0]["rank"], 1)
        self.assertIn("unknown_condition_results_retained", search["warnings"])
        self.assertEqual(second["upstream_request_id"], "upstream-2")
        self.assertEqual(
            second["identities"]["catalog_manifest_sha256"], "b" * 64
        )
        self.assertIsNone(second["identities"]["model_identity"])
        self.assertNotIn("url", search["cards"][0])
        self.assertNotIn("snippet", search["cards"][0])
        self.sessions.get(value["token"]).state.formats.include.clear()
        self.assertEqual(first["state_after"]["formats"], formats(["CSV"]))
        self.assertTrue(second["capture"]["complete"])

    def test_reranker_scores_and_plan_reach_the_trace_not_the_browser(
        self,
    ):
        upstream = EngineUpstream(rerank_enabled=True)
        upstream.backend.english = {"topic_en": ["climate", "climatology"]}
        original = upstream.backend.call
        ranked = {}

        async def scored(operation, payload, timeout):
            if operation == "rerank":
                for document in payload["passages"]:
                    ranked[document] = payload["query"]
                return rank_scores(
                    [
                        5.0
                        if payload["query"] == "climate"
                        else RELEVANCE_FLOOR - 1 - i
                        for i in range(len(payload["passages"]))
                    ]
                )
            value = await original(operation, payload, timeout)
            if operation == "retrieve":
                value["results"][0].update(
                    title="Climate observations",
                    tags=["climate"],
                    notes="Monthly data.",
                )
            return value

        upstream.backend.call = scored
        client = self.start(upstream)
        _, headers = self.session(client)
        root, records = logging.getLogger(), RecordingHandler()
        self.addCleanup(root.setLevel, root.level)
        self.addCleanup(root.removeHandler, records)
        root.addHandler(records)
        root.setLevel(logging.DEBUG)
        response = self.turn(client, headers, query="2024 氣候 CSV sentinel-q")
        logging.getLogger("search.web").debug("capture-control")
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
        # Release acceptance reads the browser reply with this model.
        self.assertEqual(
            "ok", BrowserTurnResponse.model_validate(result).status
        )
        for leaked in (
            {**result, "plan": event_plan(self.sink)},
            {**result, "search": {**result["search"], "rerank_scores": None}},
        ):
            with self.assertRaisesRegex(ValueError, "trace-only field"):
                BrowserTurnResponse.model_validate(leaked)
        with self.assertRaisesRegex(ValueError, "Extra inputs"):
            BrowserTurnResponse.model_validate(
                {
                    **result,
                    "search": {**result["search"], "rerank_replay": None},
                }
            )
        event = validate_event(self.sink.events[0])
        search = event["output"]["search"]
        scores = [card["rerank_score"] for card in search["cards"]]
        self.assertEqual(5.0, scores[0])
        self.assertTrue(all(score < RELEVANCE_FLOOR for score in scores[1:]))
        self.assertEqual(1, search["relevant_count"])
        self.assertEqual("new_search", event["execution"]["plan"]["action"])
        self.assertNotIn("reranker_scores", event["unavailable_trace"])
        self.assertNotIn("reranker_replay", event["unavailable_trace"])
        self.assertIn("reranker_complete_order", event["unavailable_trace"])
        replay = search["rerank_replay"]
        self.assertEqual(
            (MODEL_ID, MODEL_REVISION),
            (replay["model_id"], replay["model_revision"]),
        )
        self.assertEqual({"climate", "氣候"}, set(ranked.values()))
        self.assertEqual(
            {
                sha256(document.encode()).hexdigest(): (
                    sha256(query.encode()).hexdigest(),
                    query if query == "氣候" else None,
                )
                for document, query in ranked.items()
            },
            {
                card["passage_sha256"]: (
                    replay["queries"][card["query_index"]]["sha256"],
                    replay["queries"][card["query_index"]].get("text"),
                )
                for card in replay["inputs"]
            },
        )
        self.assertNotIn("climate", json.dumps(replay))
        self.assertEqual(
            [card["dataset_id"] for card in search["cards"]],
            [entry["dataset_id"] for entry in replay["inputs"]],
        )

    def test_chinese_translation_is_absent_from_the_executed_trace_plan(self):
        upstream = EngineUpstream(rerank_enabled=True)
        translation = "氣候觀測翻譯"
        original = upstream.backend.call

        async def translated(operation, payload, timeout):
            if operation == "conversation_plan":
                return {
                    **PLAN,
                    "topic": "climate observations",
                    "topic_zh": translation,
                }
            return await original(operation, payload, timeout)

        upstream.backend.call = translated
        client = self.start(upstream)
        _, headers = self.session(client)
        self.assertEqual(
            200,
            self.turn(
                client, headers, query="Find climate observations"
            ).status_code,
        )
        event = validate_event(self.sink.events[0])
        self.assertIsNone(event["execution"]["plan"]["topic_zh"])
        replay = event["output"]["search"]["rerank_replay"]
        self.assertEqual(
            [{"sha256": sha256(translation.encode()).hexdigest()}],
            replay["queries"],
        )
        self.assertNotIn(translation, json.dumps(event, ensure_ascii=False))

    def test_near_limit_twenty_cards_keep_search_and_omit_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            key.write_text(KEY + "\n")
            key.chmod(0o600)
            source = LargeReplayBackend()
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
            with patch("search.web.upstream.httpx.AsyncClient", bridge.client):
                self._check_replay_response_sizes(client, source, bridge)

    def _check_replay_response_sizes(self, client, source, bridge):
        _, headers = self.session(client, capture=False)
        self.assertEqual(200, self.turn(client, headers, top_k=20).status_code)
        plain_size, plain_headers, plain_payload = bridge.last
        self.assertNotIn("X-Search-Rerank-Replay-V1", plain_headers)

        source.format_padding = MAX_TURN_RESPONSE_BYTES - plain_size - 700
        _, headers = self.session(client)
        response = self.turn(client, headers, top_k=20)
        near_size, near_headers, _ = bridge.last
        self.assertLess(MAX_TURN_RESPONSE_BYTES - 1024, near_size)
        self.assertEqual(200, response.status_code)
        self.assertLessEqual(near_size, MAX_TURN_RESPONSE_BYTES)
        self.assertEqual(20, len(response.json()["result"]["search"]["cards"]))
        self.assertNotIn("X-Search-Rerank-Replay-V1", near_headers)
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
        self.assertLess(abs(plain_size - tagged_size), MAX_STAGE_BYTES)
        self.assertEqual("executed", bridge.stage_reply["status"]["rerank"])
        header = tagged_headers["X-Search-Rerank-Replay-V1"]
        self.assertGreater(len(header), 1024)
        self.assertLess(len(header), 6 * 1024)
        replay = self.sink.events[-1]["output"]["search"]["rerank_replay"]
        self.assertEqual(20, len(replay["inputs"]))
        self.assertLess(len(json.dumps(replay).encode()), 6 * 1024)

    def _stage_website(self, directory, *, backend=None, max_turns=1):
        key = directory / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        settings = replace(
            self.settings,
            key_file=key,
            trace_root=directory / "traces",
            trace_limits=replace(
                self.settings.trace_limits, max_turns=max_turns
            ),
        )
        api = create_api(
            Settings(
                "b" * 40,
                "b" * 64,
                Path("/catalog") / ("sha256-" + "1" * 64),
                key,
                rerank_enabled=True,
            ),
            backend or StageBackend(),
        )
        bridge = ReplayHTTPBridge(api)
        client = ASGITestClient(create_app(settings, Upstream(settings)))
        self.addCleanup(client.close)
        return (
            client,
            bridge,
            TraceStore(settings.trace_root, settings.trace_limits),
        )

    def _turn_and_overview(self, client, capture):
        session, headers = self.session(client, capture=capture)
        turn = self.turn(client, headers, top_k=5)
        self.assertEqual(200, turn.status_code, turn.text)
        result = turn.json()["result"]
        result.pop("timing_ms")
        result["search"].pop("timing_ms")
        result["search"].pop("request_id")
        overview = client.post(
            "/api/overview", json={"version": 1}, headers=headers
        )
        self.assertEqual(200, overview.status_code, overview.text)
        return session["trace"]["test_session_id"], result, overview.json()

    def test_search_ranking_and_overview_are_identical_with_consent(self):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(Path(temporary))
            with (
                patch("search.web.upstream.httpx.AsyncClient", bridge.client),
                patch(
                    "search.web.app.utc_now",
                    return_value="2026-12-07T00:00:00Z",
                ),
            ):
                disabled, plain, plain_overview = self._turn_and_overview(
                    client, False
                )
                identifier, traced, traced_overview = self._turn_and_overview(
                    client, True
                )
            self.assertIsNone(disabled)
            self.assertEqual([None, None, "1", "1"], bridge.sent_stage_header)
            self.assertEqual(plain, traced)
            self.assertEqual(plain_overview, traced_overview)
            self.assertEqual(1, len(traced_overview["overview"]["sentences"]))
            expected = [
                (f"00000000-0000-0000-0000-{i:012d}", (i - 1) / 4)
                for i in range(20, 0, -1)
            ]
            self.assertEqual(
                [expected[:5], expected[:5]], bridge.turn_rankings
            )
            self.assertEqual(
                [identifier for identifier, _ in expected[:5]],
                [card["dataset_id"] for card in traced["search"]["cards"]],
            )
            self.assertNotIn("stage_trace", traced)
            self.assertNotIn("stage_trace", traced_overview)
            client.close()
            export = store.export(identifier)
            self.assertTrue(export["complete"])
            self.assertEqual(1, len(export["events"]))
            self._check_observed_turn(export["events"][0], expected)

    def _check_observed_turn(self, event, expected):
        stages, overview = event["stages"], event["overview"]
        self.assertIsNotNone(stages)
        self.assertEqual("executed", stages["status"]["planning"])
        self.assertEqual("executed", stages["status"]["conditions"])
        self.assertEqual("executed", stages["status"]["rerank"])
        self.assertEqual(
            expected,
            [(row["dataset_id"], row["score"]) for row in stages["rerank"]],
        )
        self.assertEqual(
            expected[:5],
            [
                (row["dataset_id"], row["rerank_score"])
                for row in event["output"]["search"]["cards"]
            ],
        )
        self.assertEqual("executed", overview["status"])
        self.assertEqual(
            [row["dataset_id"] for row in event["output"]["search"]["cards"]],
            overview["dataset_ids"],
        )
        first, second = overview["candidates"]
        self.assertEqual("資料集包含 CSV 檔案。", first["raw_text"])
        self.assertEqual("kept", first["decision"])
        self.assertNotEqual("kept", second["decision"])
        self.assertIn("…", second["raw_text"])
        for private in ("小王", "analyst", "example.test", "fixture-secret"):
            self.assertNotIn(private, str(overview))

    def test_unrequested_stages_are_rejected_on_turn_and_overview(self):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, _ = self._stage_website(Path(temporary))
            with patch("search.web.upstream.httpx.AsyncClient", bridge.client):
                _, headers = self.session(client, capture=False)
                self.assertEqual(200, self.turn(client, headers).status_code)
                bridge.extra_stage = True
                overview = client.post(
                    "/api/overview", json={"version": 1}, headers=headers
                )
                self.assertEqual(503, overview.status_code)
                self.assertEqual(
                    503, self.turn(client, headers, version=1).status_code
                )

    def test_overview_503_without_internal_error_is_unmeasured(self):
        with tempfile.TemporaryDirectory() as temporary:
            backend = StageBackend()
            backend.overview_unavailable = True
            client, bridge, store = self._stage_website(
                Path(temporary), backend=backend
            )
            with patch("search.web.upstream.httpx.AsyncClient", bridge.client):
                session, headers = self.session(client)
                self.assertEqual(200, self.turn(client, headers).status_code)
                outcome = client.post(
                    "/api/overview", json={"version": 1}, headers=headers
                )
                self.assertEqual(503, outcome.status_code)
                self.assertEqual("unmeasured", bridge.stage_reply["status"])
            client.close()
            event = store.export(session["trace"]["test_session_id"])[
                "events"
            ][0]
            self.assertEqual("unmeasured", event["overview"]["status"])

    def test_overview_retry_cannot_replace_a_newer_turn_with_the_same_cards(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(
                Path(temporary), max_turns=2
            )
            with patch("search.web.upstream.httpx.AsyncClient", bridge.client):
                session, headers = self.session(client)
                self._interleave_overviews(client, bridge, headers)
            client.close()
            turns = store.export(session["trace"]["test_session_id"])["events"]
            self.assertEqual("not_requested", turns[0]["overview"]["reason"])
            self.assertEqual("validated", turns[1]["overview"]["reason"])

    def _interleave_overviews(self, client, bridge, headers):
        started, release = threading.Event(), threading.Event()
        request = bridge.request

        async def refuse_first_overview(outgoing):
            if outgoing.url.path == "/v1/overview" and not started.is_set():
                started.set()
                await asyncio.to_thread(release.wait, 5)
                return httpx.Response(429)
            return await request(outgoing)

        def overview(version):
            return client.post(
                "/api/overview", json={"version": version}, headers=headers
            )

        self.assertEqual(200, self.turn(client, headers).status_code)
        replies = []
        with patch.object(bridge, "request", refuse_first_overview):
            thread = threading.Thread(
                target=lambda: replies.append(overview(1))
            )
            thread.start()
            try:
                self.assertTrue(started.wait(2))
                result = self.turn(
                    client, headers, version=1, query="氣候 CSV"
                )
                self.assertEqual(200, result.status_code, result.text)
                first, second = bridge.turn_rankings
                self.assertEqual(first, second)
            finally:
                release.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(429, replies[0].status_code)
        self.assertEqual(200, overview(2).status_code)
        self.assertEqual("氣候 CSV", bridge.last[2]["query"])

    def test_real_writer_round_trip_keeps_default_payload_absent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "traces"
            client = ASGITestClient(
                create_app(
                    replace(self.settings, trace_root=root),
                    EngineUpstream(),
                    self.sessions,
                )
            )
            self.addCleanup(client.close)
            _, default_headers = self.session(client, capture=False)
            self.turn(client, default_headers, query="unconsented sentinel")
            client.close()
            client = ASGITestClient(
                create_app(
                    replace(self.settings, trace_root=root),
                    EngineUpstream(),
                    self.sessions,
                )
            )
            self.addCleanup(client.close)
            value, headers = self.session(client)
            self.turn(client, headers)
            self.turn(client, headers, version=1, query="改2023年")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                status = client.get("/api/session", headers=headers).json()[
                    "trace"
                ]
                if status["capture_status"] == "captured":
                    break
                time.sleep(0.01)
            self.assertEqual(status["capture_status"], "captured")
            identifier = value["trace"]["test_session_id"]
            self.assertFalse(TraceStore(root).export(identifier)["complete"])
            client.close()
            exported = TraceStore(root).export(identifier)
            self.assertTrue(exported["complete"])
            self.assertEqual(len(exported["events"]), 2)
            self.assertNotIn("unconsented sentinel", json.dumps(exported))
            self.assertEqual(
                {name.name for name in root.iterdir()},
                {".trace.lock", identifier},
            )

    def test_unavailable_attempts_do_not_advance_committed_version(self):
        client = self.start()
        value, headers = self.session(client)
        self.upstream.error = UpstreamError()
        self.assertEqual(self.turn(client, headers).status_code, 503)
        self.upstream.error = None
        self.upstream.status = "unavailable"
        self.assertEqual(self.turn(client, headers).status_code, 503)
        self.upstream.status = "ok"
        self.assertEqual(self.turn(client, headers).status_code, 200)
        self.assertEqual(
            [event["turn"] for event in self.sink.events], [1, 2, 3]
        )
        self.assertEqual(
            [event["output"]["version"] for event in self.sink.events],
            [0, 0, 1],
        )
        self.assertEqual(self.sessions.get(value["token"]).version, 1)
        self.assertFalse(self.sink.events[0]["capture"]["complete"])
        self.assertEqual(
            self.sink.events[1]["capture"]["gaps"], ["result_unavailable"]
        )

    def test_clarification_and_rejection_keep_before_after_pending(self):
        client = self.start()
        _, headers = self.session(client)
        self.upstream.status = "clarification_required"
        self.turn(client, headers, query="最近水質")
        self.upstream.status = "rejected"
        self.turn(client, headers, version=1, query="無關問題")
        first, second = self.sink.events
        self.assertIsNone(first["pending_before"])
        self.assertEqual(first["pending_after"], "最近水質")
        self.assertEqual(second["pending_before"], second["pending_after"])
        self.assertEqual(second["state_before"], second["state_after"])

    def test_degraded_turn_is_a_complete_unchanged_state_record(self):
        client = self.start()
        _, headers = self.session(client)
        self.assertEqual(self.turn(client, headers).status_code, 200)
        self.upstream.status = "degraded"
        response = self.turn(client, headers, version=1, query="只要 PDF")
        self.assertEqual(response.status_code, 200, response.text)
        event = validate_event(self.sink.events[-1])
        self.assertTrue(event["capture"]["complete"], event["capture"])
        self.assertEqual(event["output"]["status"], "degraded")
        self.assertIsNone(event["execution"]["plan"])
        self.assertEqual(event["state_before"], event["state_after"])
        self.assertEqual(event["state_before"], event["output"]["state"])
        self.assertIsNone(event["output"]["search"]["applied_conditions"])

    def test_sink_and_projection_failure_preserve_search_and_mark_gaps(self):
        client = self.start()
        value, headers = self.session(client)
        self.sink.failure = OSError("private sentinel")
        reply = self.turn(client, headers)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(
            reply.json()["trace"]["capture_status"], "unavailable"
        )
        self.assertEqual(self.sessions.get(value["token"]).version, 1)
        self.assertEqual(self.sink.gaps[-1][-1], "unavailable")
        with patch(
            "search.web.trace.SearchTrace.begin", side_effect=ValueError
        ):
            reply = self.turn(client, headers, version=1)
        self.assertEqual(reply.status_code, 200)
        self.assertFalse(self.sessions.get(value["token"]).busy)
        self.assertEqual(self.sessions.get(value["token"]).version, 2)
        self.assertEqual(self.sink.gaps[-1][-1], "projection_invalid")
        self.assertNotIn("private sentinel", reply.text)

    def test_withdraw_fences_inflight_upstream_without_waiting(self):
        upstream = GatedUpstream()
        client = self.start(upstream)
        value, headers = self.session(client)
        replies = []
        thread = threading.Thread(
            target=lambda: replies.append(self.turn(client, headers))
        )
        thread.start()
        self.addCleanup(upstream.release.set)
        self.assertTrue(upstream.started.wait(2))
        try:
            response = client.request(
                "PATCH",
                "/api/session",
                json={"capture": False},
                headers=headers,
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["trace"]["enabled"])
            self.assertEqual(
                response.json()["trace"]["deletion_status"], "complete"
            )
        finally:
            upstream.release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(replies[0].status_code, 200)
        self.assertFalse(replies[0].json()["trace"]["enabled"])
        self.assertEqual(self.sink.events, [])
        self.assertEqual(self.sessions.get(value["token"]).version, 1)
        self.turn(client, headers, version=1)
        self.assertEqual(self.sink.events, [])

    def test_withdraw_and_reset_report_pending_without_claiming_deleted(self):
        client = self.start()
        _, headers = self.session(client)
        self.turn(client, headers)
        self.sink.deletion = "pending"
        response = client.request(
            "PATCH", "/api/session", json={"capture": False}, headers=headers
        )
        self.assertEqual(
            response.json()["trace"]["deletion_status"], "pending"
        )
        for body in ({"capture": True}, {"capture": 0}, {}):
            response = client.request(
                "PATCH", "/api/session", json=body, headers=headers
            )
            self.assertEqual(response.status_code, 422)
        response = client.delete("/api/session", headers=headers)
        self.assertEqual(
            response.json()["trace"]["deletion_status"], "pending"
        )
        self.assertEqual(self.sessions.items, {})

    def test_owner_origin_and_token_cannot_be_replaced_by_test_identifier(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "key"
            path.write_text("d" * 64)
            path.chmod(0o600)
            client = self.start(
                settings=replace(self.settings, edge_secret_file=path)
            )
            value, headers = self.session(client, headers=public_headers())
            for change, status in (
                ({"Origin": "https://evil.example"}, 403),
                ({"X-Depositar-Subject": "b" * 64}, 410),
                (
                    {
                        "Authorization": "Bearer "
                        + value["trace"]["test_session_id"]
                    },
                    401,
                ),
            ):
                response = client.request(
                    "PATCH",
                    "/api/session",
                    json={"capture": False},
                    headers={**headers, **change},
                )
                self.assertEqual(response.status_code, status)
            self.assertTrue(
                self.sessions.get(
                    value["token"], "user:" + "a" * 64
                ).capture_enabled
            )
            self.assertEqual(self.sink.revoked, {})

    def test_development_labels_are_unavailable_source_identities(self):
        class UnboundUpstream(FakeUpstream):
            async def turn(
                self,
                payload,
                client=None,
                network=None,
                session=None,
                **options,
            ):
                result = await super().turn(
                    payload, client, network, session, **options
                )
                result.revision = "development"
                return result

        client = self.start(
            UnboundUpstream(), replace(self.settings, revision="development")
        )
        _, headers = self.session(client)
        self.assertEqual(self.turn(client, headers).status_code, 200)
        event = self.sink.events[0]
        self.assertIsNone(event["identities"]["bff_revision"])
        self.assertIsNone(event["identities"]["backend_revision"])
        self.assertIn("bff_identity", event["unavailable_trace"])
        self.assertIn("backend_identity", event["unavailable_trace"])

    def test_credentials_and_unlisted_fields_never_enter_event(self):
        client = self.start(EngineUpstream())
        value, headers = self.session(client)
        headers.update(Cookie="cookie-sentinel", X_Config="config-sentinel")
        self.turn(client, headers)
        raw = json.dumps(self.sink.events)
        for sentinel in (
            value["token"],
            "cookie-sentinel",
            "config-sentinel",
            "/unused-private",
            "/unused",
        ):
            self.assertNotIn(sentinel, raw)
        self.assertNotIn("authorization", raw.lower())
        self.assertNotIn("resource_context", raw)
        self.assertNotIn("rank_fusion_score", raw)

    def test_public_owner_manages_inflight_synthetic_capture(self):
        # This injected private sink is synthetic; public profiles stay off.
        with tempfile.TemporaryDirectory() as temporary:
            key = Path(temporary) / "edge-key"
            key.write_text("d" * 64)
            key.chmod(0o600)
            upstream = GatedUpstream()
            client = self.start(
                upstream,
                replace(self.settings, edge_secret_file=key),
            )
            value, headers = self.session(client, headers=public_headers())
            session = self.sessions.get(value["token"], "user:" + "a" * 64)
            before = (
                session.version,
                session.state.model_dump(),
                session.pending,
            )
            replies = []
            thread = threading.Thread(
                target=lambda: replies.append(self.turn(client, headers))
            )
            thread.start()
            try:
                self.assertTrue(upstream.started.wait(2))
                read_headers = {
                    name: item
                    for name, item in headers.items()
                    if name != "Origin"
                }
                read = client.get("/api/session", headers=read_headers)
                self.assertEqual(read.status_code, 200)
                self.assertEqual(set(read.json()), {"trace"})
                self.assertTrue(read.json()["trace"]["enabled"])
                other = {**headers, "X-Depositar-Subject": "b" * 64}
                self.assertEqual(
                    client.get("/api/session", headers=other).status_code, 410
                )
                denied = client.request(
                    "PATCH",
                    "/api/session",
                    json={"capture": False},
                    headers=other,
                )
                self.assertEqual(denied.status_code, 410)
                self.assertEqual(session.trace_epoch, 0)
                self.assertEqual(self.sink.revoked, {})
                withdrawn = client.request(
                    "PATCH",
                    "/api/session",
                    json={"capture": False},
                    headers=headers,
                )
                self.assertEqual(withdrawn.status_code, 200)
                self.assertFalse(withdrawn.json()["trace"]["enabled"])
                self.assertEqual(session.trace_epoch, 1)
                self.assertTrue(session.busy)
                self.assertEqual(
                    (
                        session.version,
                        session.state.model_dump(),
                        session.pending,
                    ),
                    before,
                )
                self.assertEqual(upstream.calls, [])
                stopped = client.get("/api/session", headers=read_headers)
                self.assertFalse(stopped.json()["trace"]["enabled"])
            finally:
                upstream.release.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(replies[0].status_code, 200)
            self.assertFalse(replies[0].json()["trace"]["enabled"])
            self.assertEqual(self.sink.events, [])
            self.assertEqual(session.version, 1)
            self.assertFalse(session.busy)
            self.assertEqual(len(upstream.calls), 1)


class TraceSettingsTests(unittest.TestCase):
    def test_limits_and_root_reject_unbounded_or_unsafe_values(self):
        for values in (
            {"queue_items": 0},
            {"shutdown_seconds": float("inf")},
            {"max_turns": 101},
            {"queue_bytes": True},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                TraceLimits(**values)
        for root in (Path("relative"), Path("/"), Path("/a/../b")):
            with self.subTest(root=root), self.assertRaises(ValueError):
                replace(SETTINGS, trace_root=root)
        with patch.dict(
            "os.environ",
            {
                "WEB_ORIGIN": ORIGIN,
                "WEB_UPSTREAM": SETTINGS.upstream,
                "WEB_TRACE_ROOT": "/private/traces",
                "WEB_TRACE_QUEUE_ITEMS": "2",
            },
            clear=True,
        ):
            settings = WebSettings.from_environment()
        self.assertEqual(settings.trace_limits.queue_items, 2)
        self.assertEqual(settings.trace_root, Path("/private/traces"))
