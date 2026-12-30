"""Provide a trace sink, test clients and private replay fixtures."""

import asyncio
import copy
import json
import logging
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.conversation.overview.sentences import checked_sentences
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import RERANK_REPLAY_FIELD
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_replies import measure_model_call
from depositarai.api.shared.stages import (
    STAGE_METRICS_HEADER,
    STAGE_TRACE_HEADER,
    capture_stages,
)
from depositarai.http_server.app_events import TurnEvent
from depositarai.trace.limits import TraceLimits
from depositarai.trace.store import TraceStore
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import TRACE_VISITOR_WINDOW, Sessions
from depositarai.website_backend.turn import send_turn_and_update_session
from depositarai.website_backend.upstream import Upstream
from depositarai.website_backend.visitor_data import Operator
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    KEY,
    ConversationFixture,
    planner_reply,
    ranked_with_digests,
    report,
    result,
)
from tests.support.overview_fixtures import conditions, document, draft
from tests.support.private_files import private_text
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream
from tests.trace.fixtures import NOTICE_VERSION

PRIVATE_DRAFT_VALUES = (
    "202-555-0147",
    "2001:db8::a42",
    "fixtureCredentialZ9pQ7k2",
)


class MemorySink:
    def __init__(self):
        self.events, self.gaps, self.revoked = [], [], {}
        self.reservations = set()
        self.failure = None
        self.deletion = "complete"

    def start(self):
        pass

    def close(self, timeout):
        self.timeout = timeout

    def reserve(self, test_id, _expires):
        self.reservations.add(test_id)
        return "ready"

    def extend_reservation(self, test_id, _expires):
        assert test_id in self.reservations

    def release_reservation(self, test_id):
        self.reservations.discard(test_id)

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
            if event["shared_search_id"] != test_id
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


class RecordingHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.messages = []

    def emit(self, record):
        self.messages.append(self.format(record))


def api_settings(key: Path, **options: Any):
    bundle = Path("/catalog") / ("sha256-" + "1" * 64)
    return Settings("b" * 40, "b" * 64, bundle, key, **options)


class EngineUpstream:
    def __init__(self, *, rerank_enabled=False):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(
            api_settings(Path("/unused"), rerank_enabled=rerank_enabled),
            self.backend,
        )
        self.number = 0
        self.roles = {"2024": "include", "CSV": "include"}

    async def catalog_snapshot(self):
        """Name no catalog, so that no count can be recovered."""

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
        first = self.number == 1
        self.backend.plan = {
            "kind": "new_search" if first else "refine",
            "topic": "氣候" if first else None,
            "roles": self.roles if first else {"2023年": "include"},
        }
        with capture_stages(capture_replay) as stages:
            response = await self.engine.turn(
                TurnRequest.model_validate(payload),
                f"upstream-{self.number}",
                capture_replay=capture_replay,
            )
        if stages is not None:
            response._stage_trace = stages.turn_data()
        return response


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
    shared_publisher_cards = 0

    async def call(self, operation, payload, timeout):
        if operation == "rerank":
            return ranked_with_digests([5.0] * len(payload["passages"]))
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
                organization_id=(
                    "shared"
                    if index >= 20 - self.shared_publisher_cards
                    else f"org-{index}"
                ),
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
        self.sent_stage_headers = []
        self.turn_rankings = []
        self.extra_stage = False
        self.bad_overview_citations = False
        self.wrong_overview_source = False
        self.transport = httpx.ASGITransport(app=api)
        self.async_client = httpx.AsyncClient

    async def request(self, request):
        response = await self.transport.handle_async_request(request)
        raw = await response.aread()
        if request.method == "GET":
            return response
        value = response.json()
        self.sent_stage_headers.append(
            (
                request.headers.get(STAGE_TRACE_HEADER),
                request.headers.get(STAGE_METRICS_HEADER),
            )
        )
        self.stage_reply = value.get("stage_trace")
        self.replay_reply = value.get(RERANK_REPLAY_FIELD)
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
        if self.bad_overview_citations and request.url.path == "/v1/overview":
            value["stage_trace"]["dataset_cited"] = [False] * 5
            return httpx.Response(response.status_code, json=value)
        if self.wrong_overview_source and request.url.path == "/v1/overview":
            stage = value["stage_trace"]
            stage["candidates"][0]["sources"] = [2]
            stage["dataset_cited"] = [False, True, False, False, False]
            return httpx.Response(response.status_code, json=value)
        return response

    def mock_client(self):
        """Send the requests of the website to the API in this process."""
        return patch(
            "depositarai.website_backend.upstream.httpx.AsyncClient",
            self.client,
        )

    def client(self, **options):
        return self.async_client(
            transport=httpx.MockTransport(self.request), **options
        )


class StageBackend(LargeReplayBackend):
    overview_unavailable = False

    async def call(self, operation, payload, timeout):
        if operation == "conversation_plan":
            topic = json.loads(payload["message"])["message"]
            plan = {
                "kind": "new_search",
                "topic": topic,
                "roles": self.plan.get("roles", {}),
            }
            return measure_model_call(
                operation,
                lambda *_: planner_reply(payload, plan),
                payload["message"],
                topic,
                {},
            )
        if operation == "rerank":
            return ranked_with_digests(
                [
                    int(text.split(maxsplit=3)[2]) / 4
                    for text in payload["passages"]
                ]
            )
        if operation != "conversation_overview":
            return await super().call(operation, payload, timeout)
        if self.overview_unavailable:
            return {"status": "unavailable", "sentences": [], "model_ms": 0.0}
        sentences, counts = checked_sentences(
            [
                draft(1, "收錄逐日的氣溫"),
                draft(2, "聯繫 " + " ".join(PRIVATE_DRAFT_VALUES), "no"),
                draft(2025550147, "收錄逐日的氣溫"),
            ],
            [
                dataset_input(
                    number,
                    document(str(number), title="氣溫觀測"),
                    conditions(None, None),
                )
                for number in (1, 2)
            ],
            payload["query"],
            english=False,
        )
        return {
            "status": "ok" if sentences else "none",
            "sentences": sentences,
            "sentence_counts": counts,
            "model_ms": 1.0,
        }


OPERATOR = Operator("Example Operator", "privacy@example.test")


class AllowanceStoreFixture(Sessions):
    has_persistent_trace_allowances = True

    def __init__(self):
        super().__init__()
        self.claims = {}

    async def claim_trace_slot(self, network):
        now = self.clock()
        if self.claims.get(network, 0) > now:
            return False
        self.claims[network] = now + TRACE_VISITOR_WINDOW
        return True


# After client.close(), the tests read what the writer wrote. The one second
# of the product is too short for a slow disk, and the writer then stops.
PATIENT = TraceLimits(shutdown_seconds=10)


class TraceFixture(unittest.TestCase):
    def setUp(self):
        self.sink, self.sessions = MemorySink(), Sessions()
        self.upstream = FakeUpstream()
        self.settings = replace(
            SETTINGS, trace_root=Path("/unused-private"), trace_limits=PATIENT
        )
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

    def record_debug_logs(self):
        root, records = logging.getLogger(), RecordingHandler()
        self.addCleanup(root.setLevel, root.level)
        self.addCleanup(root.removeHandler, records)
        root.addHandler(records)
        root.setLevel(logging.DEBUG)
        return records

    def session(self, client, *, capture=True, headers=None):
        response = client.post(
            "/api/session",
            json={"capture": True, "consent_version": NOTICE_VERSION}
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

    def answer_with(self, trace, session, reply):
        """Send one question whose answer comes from `reply`."""
        context = {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"}
        turn = TurnRequest(
            query="Rain?",
            state=session.state,
            context=context,
            **session.previous_turn(),
        )

        async def answer(payload, *_keys, **_options):
            return TurnResponse(
                status="ok",
                message="Rain",
                state=session.state,
                revision="b" * 40,
                **reply(payload),
            )

        with patch.object(self.upstream, "turn", answer):
            response, _ = asyncio.run(
                send_turn_and_update_session(
                    turn,
                    session,
                    self.upstream,
                    trace,
                    context,
                    event=TurnEvent("request", "session", turn.query),
                )
            )
        return response.data

    def _wait_trace_status(self, client, headers, key, expected):
        deadline = time.monotonic() + PATIENT.shutdown_seconds
        while True:
            status = client.get("/api/session", headers=headers).json()[
                "trace"
            ]
            if status[key] == expected or time.monotonic() >= deadline:
                self.assertEqual(expected, status[key])
                return
            time.sleep(0.01)

    def _stage_website(
        self, directory, *, backend=None, max_turns=1, sessions=None
    ):
        key = private_text(directory / "key", KEY + "\n")
        settings = replace(
            self.settings,
            key_file=key,
            trace_root=directory / "traces",
            trace_limits=replace(
                self.settings.trace_limits, max_turns=max_turns
            ),
        )
        api = create_api(
            api_settings(key, rerank_enabled=True), backend or StageBackend()
        )
        bridge = ReplayHTTPBridge(api)
        client = ASGITestClient(
            create_app(settings, Upstream(settings), sessions)
        )
        self.addCleanup(client.close)
        return (
            client,
            bridge,
            TraceStore(settings.trace_root, settings.trace_limits),
        )

    def _turn_and_overview(self, client, capture, **turn_options):
        session, headers = self.session(client, capture=capture)
        turn = self.turn(client, headers, **turn_options)
        self.assertEqual(200, turn.status_code, turn.text)
        result = turn.json()["result"]
        result.pop("timing_ms")
        overview = client.post(
            "/api/overview", json={"version": 1}, headers=headers
        )
        self.assertEqual(200, overview.status_code, overview.text)
        return session["trace"]["shared_search_id"], result, overview.json()
