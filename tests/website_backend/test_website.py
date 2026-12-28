"""RAM session isolation, same-origin boundary, failure atomicity and
deadlines.
"""

import asyncio
import copy
import json
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import httpx

from depositarai import eligibility
from depositarai.api.conversation.actions import EditConditions
from depositarai.api.conversation.app import _turn_response_data
from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.conversation.changes import condition_changes
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.turn.ask import planner_request, read_reply
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import (
    MESSAGES,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_plan import TurnPlan
from depositarai.api.conversation.wire.turn_replies import (
    MAX_TURN_RESPONSE_BYTES,
    TRACE_ONLY,
    TURN_CONTRACT_HEADER,
    TurnResponse,
    turn_response_budget,
)
from depositarai.api.conversation.wire.types import (
    SearchState,
    ShownRecord,
    TurnRequest,
)
from depositarai.api.retrieval import index as retrieval_index
from depositarai.api.retrieval.card_fields import (
    MAX_TURN_CITATION_BYTES,
    MAX_TURN_LANGUAGE_BYTES,
    MAX_TURN_PRESENTATION_BYTES,
    card_presentation_bytes,
)
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.retrieval.results import _card
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.admission import (
    Busy,
    ConcurrencyLimit,
    FairQueue,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.backend import MAX_WORKER_BYTES, LocalBackend
from depositarai.api.shared.config import Settings
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.http_server.app_events import TurnEvent
from depositarai.http_server.application import Application
from depositarai.operations.shared.paths import repository_root
from depositarai.reranker.contract import rank_scores
from depositarai.serialization import compact_json
from depositarai.trace.worker import TraceSink
from depositarai.website_backend import site_notice
from depositarai.website_backend import upstream as api
from depositarai.website_backend.app import _turn, create_app
from depositarai.website_backend.boundary import WebBoundary, problem
from depositarai.website_backend.identity import EdgeIdentity
from depositarai.website_backend.interactions import (
    CardInteraction,
    interaction_proofs,
    record_interaction,
)
from depositarai.website_backend.origin import (
    NATIVE_PUBLIC_PREFIX,
    OPERATOR_PREFIX,
)
from depositarai.website_backend.public_models import PublicConditionEditor
from depositarai.website_backend.public_reply import (
    browser_turn,
    data_version,
    filter_headers,
)
from depositarai.website_backend.session_status import _can_replay
from depositarai.website_backend.sessions import (
    SavedReply,
    Session,
    SessionError,
    Sessions,
)
from depositarai.website_backend.settings import WebSettings
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.turn import _commit_catalog_turn, _settle
from depositarai.website_backend.upstream import (
    Upstream,
    UpstreamError,
)
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    REFUSAL_CALLS,
    SHOWN_RECORDS,
    ConversationFixture,
    ConversationHTTPFixture,
    browse_bundle,
    condition_document,
    facet_bundle,
    formats,
    in_memory,
    ranked_with_digests,
    report,
    result,
    without_first_dataset,
)
from tests.support.session_cache_fixture import (
    GenerationCacheFixture,
    cache_api,
    cache_turn,
    open_session,
)
from tests.support.web_support import (
    ORIGIN as ORIGIN,
)
from tests.support.web_support import (
    SETTINGS as SETTINGS,
)
from tests.support.web_support import (
    BrowserTurnResponse,
    plain_search,
)
from tests.support.web_support import (
    FakeUpstream as FakeUpstream,
)


class PublicReplyUpstream(FakeUpstream):
    async def turn(self, *args: Any, **kwargs: Any):
        result = await super().turn(*args, **kwargs)
        result.timing_ms = {"total": 12, "planning": 9}
        if result.status in {"ok", "degraded"}:
            result.search = plain_search()
            result.search.warnings = [
                "rerank_busy",
                "rerank_timeout",
                "rerank_unavailable",
                "nvidia-rerank",
            ]
        return result

    async def overview(self, _payload: dict[str, Any], **_kwargs: Any):
        return OverviewResponse(
            status="ok",
            sentences=[{"text": "資料集說明。", "sources": [1]}],
            revision="b" * 40,
            timing_ms={"generation": 12},
        )


class PublicReplyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.key = "1" * 64
        self.key_file = Path(temporary.name) / "key"
        self.key_file.write_text(self.key)
        self.key_file.chmod(0o600)
        settings = replace(SETTINGS, key_file=self.key_file)
        self.store, self.upstream = Sessions(), PublicReplyUpstream()
        self.client = ASGITestClient(
            create_app(settings, self.upstream, self.store)
        )
        self.addCleanup(self.client.close)
        self.origin = {"Origin": ORIGIN}
        session = self.client.post(
            "/api/session", json={}, headers=self.origin
        )
        self.assertEqual(session.status_code, 200)
        self.token = session.json()["token"]
        self.headers = {
            **self.origin,
            "Authorization": "Bearer " + self.token,
            "X-Search-Turn": "0:" + "c" * 32,
        }
        self.opened_session = session

    def test_new_session_uses_public_fields(self):
        self.assertEqual(
            set(self.opened_session.json()),
            {
                "token",
                "version",
                "expires_in",
                "max_turns",
                "trace",
            },
        )
        self.assertNotIn("X-BFF-Revision", self.opened_session.headers)

    def test_extension_counts_require_session_format_two(self):
        accept = {"Accept": "application/json; depositar-session=2"}
        opened = self.client.post(
            "/api/session", json={}, headers={**self.origin, **accept}
        )
        self.assertEqual(0, opened.json()["extensions"])
        self.assert_public_turn(self.post_turn())
        headers = {**self.origin, "Authorization": "Bearer " + self.token}
        old = self.client.get("/api/session", headers=headers)
        self.assertNotIn("extensions", old.json()["resume"])
        new = self.client.get("/api/session", headers={**headers, **accept})
        self.assertEqual(0, new.json()["resume"]["extensions"])

    def post_turn(self, *, path: str = "/api/turn"):
        return self.client.post(
            path,
            json={"query": "河川水質", "version": 0},
            headers=self.headers,
        )

    def assert_public_turn(self, response: httpx.Response):
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(
            set(value),
            {"version", "result", "context_used", "trace", "interaction"}
            | (
                {"condition_editor", "condition_tools", "search_versions"}
                if value["result"]["status"] == "ok"
                else set()
            ),
        )
        result = value["result"]
        self.assertEqual(
            set(result),
            {
                "status",
                "message",
                "state",
                "search",
                "timing_ms",
                "notices",
            },
        )
        self.assertEqual(result["timing_ms"], {"total": 12})
        search = result["search"]
        self.assertEqual(
            set(search),
            {
                "cards",
                "warnings",
                "parsed_conditions",
                "applied_conditions",
                "condition_counts",
                "relevant_count",
                "data_version",
            },
        )
        self.assertEqual(search["warnings"], ["rerank_fallback"])
        version = data_version("b" * 64, self.key)
        self.assertEqual(search["data_version"], version)
        self.assertNotIn("X-BFF-Revision", response.headers)
        self.assertNotIn("X-Search-Condition-Editor", response.headers)
        self.assertEqual(
            value.get("condition_editor"), value.get("condition_tools")
        )
        return value

    def test_recovery_hides_internal_fields_like_a_live_reply(self):
        live = self.assert_public_turn(self.post_turn())
        session = self.store.get(self.token)
        stored = session.saved_reply
        self.assertIn("revision", stored.result)
        stored.result["state"]["formats"]["worker_name"] = "internal"
        stored.context_used["internal_clock"] = "internal"
        recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(self.assert_public_turn(recovered), live)
        self.assertEqual(len(self.upstream.calls), 1)

    def test_operator_editor_header(self):
        response = self.post_turn(path=OPERATOR_PREFIX + "/api/turn")
        self.assertEqual(response.status_code, 200)
        self.assertIn("X-Search-Condition-Editor", response.headers)
        self.assertNotIn("condition_editor", response.json())

    def test_recovery_maps_rerank_timeout_and_hides_incomplete_identity(self):
        self.post_turn().raise_for_status()
        search = self.store.get(self.token).saved_reply.result["search"]
        search.pop("catalog_manifest_sha256")
        search["data_version"] = "data-" + "c" * 24
        search["warnings"] = ["rerank_timeout"]
        recovered = self.client.get("/api/session", headers=self.headers)
        public = recovered.raise_for_status().json()["result"]["search"]
        self.assertNotIn("data_version", public)
        self.assertEqual(public["warnings"], ["rerank_fallback"])

    def test_public_recovery_projects_catalog_groups_and_facet_values(self):
        live = self.post_turn()
        self.assert_public_turn(live)
        tools = live.json()["condition_editor"]
        self.assertEqual(4, tools["max_catalog_values"])
        self.assertEqual((1600, 2100), (tools["min_year"], tools["max_year"]))
        stored = self.store.get(self.token).saved_reply.result
        group = formats(["英文"])
        stored["state"]["language"] = {**group, "internal": "omit"}
        search = stored["search"]
        search["parsed_conditions"]["language"] = group
        search["facets"] = {
            "language": [{"value": "英文", "count": 1, "internal": "omit"}],
            "internal": [{"value": "omit", "count": 1}],
        }
        card = {
            "dataset_id": IDS[0],
            "title": "Fixture dataset",
            "url": f"https://data.depositar.io/dataset/{IDS[0]}",
            "snippet": "",
            "organization_title": "",
            "resource_formats": [],
            "temporal_coverage": {
                "start": None,
                "end": None,
                "status": "absent",
            },
            "resource_context": [],
            "condition_status": "match",
            "condition_parts": {},
        }
        search["cards"] = [
            {
                **card,
                "condition_parts": {"language": "match"},
                "inferred_language": "eng",
            },
            {
                **card,
                "dataset_id": IDS[1],
                "url": f"https://data.depositar.io/dataset/{IDS[1]}",
                "language": ["eng", "nld"],
            },
        ]
        response = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(200, response.status_code, response.text)
        public = response.json()["result"]
        self.assertEqual(group, public["state"]["language"])
        self.assertEqual(
            group, public["search"]["parsed_conditions"]["language"]
        )
        self.assertEqual(
            {"language": [{"value": "英文", "count": 1}]},
            public["search"]["facets"],
        )
        self.assertEqual(
            "match",
            public["search"]["cards"][0]["condition_parts"]["language"],
        )
        self.assertEqual(
            "eng", public["search"]["cards"][0]["inferred_language"]
        )
        self.assertEqual(
            ["eng", "nld"], public["search"]["cards"][1]["language"]
        )

    def test_the_changes_of_a_follow_up_reach_the_browser(self):
        self.assert_public_turn(self.post_turn())
        stored = self.store.get(self.token).saved_reply.result
        self.assertNotIn("changes", stored)
        before = {"topic": "氣候", "formats": formats(["PDF"])}
        after = {"topic": "氣候", "formats": formats(["CSV"])}
        changes = condition_changes(
            SearchState.model_validate(before),
            SearchState.model_validate(after),
        )
        stored["changes"] = changes.model_dump()
        response = self.client.get("/api/session", headers=self.headers)
        public = response.json()["result"]["changes"]
        self.assertEqual(["added", "removed", "kept"], list(public))
        self.assertEqual(formats(["CSV"]), public["added"]["formats"])
        self.assertEqual(formats(["PDF"]), public["removed"]["formats"])
        self.assertIsNone(public["kept"]["formats"])
        self.assertNotIn("topic", public["added"])

    def test_missing_data_version_does_not_expose_private_identity(self):
        self.key_file.unlink()
        response = self.post_turn()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("X-BFF-Revision", response.headers)
        result = response.json()["result"]
        self.assertNotIn("revision", result)
        self.assertNotIn("data_version", result["search"])
        self.assertNotIn("catalog_manifest_sha256", result["search"])
        self.assertNotIn("filter_scope", result["search"])

    def test_degraded_and_operator_replies_have_their_own_contracts(self):
        self.upstream.status = "degraded"
        private_session = self.client.post(
            OPERATOR_PREFIX + "/api/session", json={}, headers=self.origin
        )
        self.assertEqual(private_session.json()["revision"], "a" * 40)
        private = self.post_turn(path=OPERATOR_PREFIX + "/api/turn")
        self.assertEqual(private.headers["X-BFF-Revision"], "a" * 40)
        result = BrowserTurnResponse.model_validate(private.json()["result"])
        self.assertEqual(result.revision, "b" * 40)
        self.assertEqual(result.timing_ms["planning"], 9)
        self.assertEqual(result.search.ranking, "opensearch-haystack-rrf")
        self.assertEqual(result.search.catalog_manifest_sha256, "b" * 64)
        reply = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(
            self.assert_public_turn(reply)["result"]["status"], "degraded"
        )
        self.assertEqual(reply.json()["result"]["message"]["code"], "degraded")

    def test_errors_and_overview_have_only_browser_fields(self):
        invalid = self.client.post("/api/turn", json={}, headers=self.headers)
        self.assertEqual(
            invalid.json(), {"error": {"code": "invalid_request"}}
        )
        self.upstream.error = UpstreamError()
        failure = self.post_turn()
        self.assertEqual(failure.status_code, 503)
        self.assertEqual(
            failure.json()["error"], {"code": "upstream_unavailable"}
        )
        self.assertEqual(set(failure.json()), {"error", "trace"})
        self.upstream.error = None
        self.assert_public_turn(self.post_turn())
        session = self.store.get(self.token)
        from depositarai.api.conversation.wire.public_replies import (
            OverviewRequest,
        )

        session.overview = OverviewRequest(
            query="河川水質",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=["11111111-1111-1111-1111-111111111111"],
        )
        session.overview_version = 1
        session.previous_dataset_ids = tuple(session.overview.dataset_ids)
        summary = self.client.post(
            "/api/overview", json={"version": 1}, headers=self.headers
        )
        self.assertEqual(
            summary.json(),
            {
                "version": 1,
                "overview": {
                    "status": "ok",
                    "sentences": [{"text": "資料集說明。", "sources": [1]}],
                },
            },
        )

    def test_data_version_binds_the_catalog_and_service_key(self):
        version = data_version("b" * 64, self.key)
        self.assertRegex(version, r"^data-[0-9a-f]{24}$")
        self.assertNotEqual(version, data_version("c" * 64, self.key))
        self.assertNotEqual(version, data_version("b" * 64, "2" * 64))
        self.assertIsNone(data_version("development", self.key))

    def test_condition_tool_body_keeps_only_browser_fields(self):
        value = {
            "ids": {"time": "a" * 64, "revision": "internal"},
            "formats": ["CSV"],
            "min_year": 1600,
            "max_year": 2100,
            "max_formats": 4,
        }
        public = PublicConditionEditor.model_validate(value).model_dump(
            exclude_unset=True
        )
        self.assertEqual({"time": "a" * 64}, public["ids"])
        headers = {
            "x-search-condition-editor": "{}",
            "x-bff-revision": "internal",
            "retry-after": "2",
        }
        filter_headers(headers)
        self.assertEqual({"retry-after": "2"}, headers)


class SessionTests(unittest.TestCase):
    def test_a_step_notice_reaches_the_transcript(self):
        reply = TurnResponse(
            status="ok",
            state=SearchState(topic="氣候"),
            message="",
            followup_notice="A",
            notices=["B"],
            revision="b" * 40,
            plan=TurnPlan(
                action="new_search",
                topic="氣候",
                time_op="keep",
                time=None,
                formats="keep",
            ),
            search=plain_search(),
        )
        shown = browser_turn(
            {
                "version": 1,
                "context_used": {
                    "reference_date": "2026-10-28",
                    "timezone": "Asia/Taipei",
                },
                "result": reply.model_dump(exclude=TRACE_ONLY),
            },
            Path("missing"),
        )
        self.assertEqual({"text": "A"}, shown["result"]["followup_notice"])
        self.assertEqual([{"text": "B"}], shown["result"]["notices"])

    def test_turn_locale_reaches_the_search_api(self):
        session = Session(expires=100, state=SearchState(topic="氣候"))
        store = Sessions()
        for body, locale in [
            ({"query": "climate"}, "en"),
            ({"edit": {"op": "repeat"}}, "zh-TW"),
        ]:
            payload = user_turn({"version": 0, "locale": locale, **body})
            turn = upstream_turn(payload, session, store, None)
            data = turn.model_dump()
            self.assertEqual(locale, data["locale"])
            self.assertEqual(locale, type(turn).model_validate(data).locale)
        with self.assertRaises(ValueError):
            user_turn({"version": 0, "locale": "fr", "query": "climate"})

    def test_place_edit_only_accepts_the_offered_name_and_code(self):
        store = Sessions()
        session = Session(
            expires=100,
            state=SearchState.model_validate(
                {
                    "topic": "中正區 道路",
                    "place_choices": {
                        "中正區": {
                            "topic": "道路",
                            "areas": ["near:10017010", "near:63000050"],
                        }
                    },
                }
            ),
        )
        value = {"group": "place_choice", "name": "中正區", "code": "63000050"}

        def submit(fields: dict[str, str]):
            payload = user_turn(
                {"version": 0, "edit": {"op": "add", "value": fields}}
            )
            context = {
                "reference_time": "2026-09-18T00:00:00Z",
                "timezone": "Asia/Taipei",
            }
            return upstream_turn(payload, session, store, context)

        for wrong in (
            {"code": "63000030"},
            {"name": "東區"},
            {"area": "county:63000050"},
            {"intent": "only"},
        ):
            with self.subTest(wrong=wrong), self.assertRaises(SessionError):
                submit(value | wrong)
        request = submit(value)
        self.assertIsInstance(request, ConditionEditRequest)
        session.state = request.plan().apply(session.state)
        self.assertEqual("near:63000050", session.state.place)
        with self.assertRaises(SessionError):
            submit(value)

    def test_catalog_reference_with_search_plan_starts_a_new_question(self):
        store = Sessions()
        session = store.get(store.create())
        session.record_question = "First question"
        reply = TurnResponse(
            status="ok",
            reason="catalog_reference",
            message="Which dataset?",
            revision="test",
            state=SearchState(),
            plan=TurnPlan(
                action="refine",
                topic=None,
                time_op="keep",
                time=None,
                formats="keep",
            ),
        )
        _commit_catalog_turn(session, reply, "New question")
        self.assertEqual(session.record_question, "New question")
        self.assertEqual(session.version, 1)

    def test_unique_tokens_and_isolation(self):
        store = Sessions()
        a, b = store.create(), store.create()
        self.assertNotEqual(a, b)
        self.assertEqual(len(a), 43)
        store.get(a).state.topic = "private session"
        self.assertEqual(store.get(b).state.topic, "")

    def test_absolute_expiry_and_capacity(self):
        now = [0]
        store = Sessions(capacity=1, ttl=10, clock=lambda: now[0])
        token = store.create()
        store.begin(token, 0)
        with self.assertRaises(SessionError) as caught:
            store.create()
        self.assertEqual(caught.exception.status, 429)
        now[0] = 10
        with self.assertRaises(SessionError) as caught:
            store.get(token)
        self.assertEqual(caught.exception.status, 410)
        self.assertNotEqual(store.create(), token)

    def test_turn_limit_stale_version_and_busy(self):
        store = Sessions(max_turns=1)
        token = store.create()
        with self.assertRaises(SessionError) as caught:
            store.begin(token, 1)
        self.assertEqual(caught.exception.status, 409)
        item = store.begin(token, 0)
        with self.assertRaises(SessionError) as caught:
            store.begin(token, 0)
        self.assertEqual(caught.exception.status, 429)
        item.busy, item.version = False, 1
        with self.assertRaises(SessionError) as caught:
            store.begin(token, 1)
        self.assertEqual(caught.exception.status, 410)

    def test_delete_is_idempotent(self):
        store = Sessions()
        token = store.create()
        store.delete(token)
        store.delete(token)
        self.assertEqual(store.items, {})


class WebHTTPTests(unittest.TestCase):
    def setUp(self):
        self.store, self.upstream = Sessions(), FakeUpstream()
        self.client = ASGITestClient(
            create_app(SETTINGS, self.upstream, self.store),
            raise_app_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.headers = {"Origin": ORIGIN}
        self.token = self.client.post(
            "/api/session", json={}, headers=self.headers
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token

    def turn(self, **kwargs: Any):
        return self.client.post(
            "/api/turn",
            json={"query": "氣候", "version": 0, **kwargs},
            headers=self.headers,
        )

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

    def test_catalog_followups_use_session_card_order_and_focus(self):
        backend = ConversationFixture()
        settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
        )
        engine = ConversationEngine(settings, backend)
        calls = []

        async def run(payload: dict[str, Any], *_args: Any, **_kwargs: Any):
            calls.append(payload)
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        first_record = result(1, 1.0)
        second_record = result(2, 0.5)
        bundle = SimpleNamespace(
            documents=[first_record, second_record],
            by_id={IDS[0]: first_record, IDS[1]: second_record},
            condition_metadata={
                row["dataset_id"]: {"title": row["title"]}
                for row in (first_record, second_record)
            },
        )
        corpus = {
            IDS[1]: (
                {
                    "id": IDS[2],
                    "name": "Shore maps v2025-12",
                    "format": "CSV",
                    "description": "Maps of coastal test stations.",
                    "url": "https://example.test/shore-maps.csv",
                    "size": 590,
                    "created": "2025-12-04",
                    "last_modified": "2025-12-06",
                },
            )
        }
        backend.catalog_answer = {
            "status": "answer",
            "order": "as_selected",
            "citations": [
                {"resource": 1, "fields": ["format", "version_date"]}
            ],
        }
        with (
            patch.object(self.upstream, "turn", side_effect=run),
            patch(
                "depositarai.api.conversation.catalog_records.sealed_bundle",
                return_value=bundle,
            ),
            patch(
                "depositarai.api.conversation.catalog_records.catalog_display_metadata",
                return_value={
                    key: {"resources": value} for key, value in corpus.items()
                },
            ),
        ):
            first = self.turn(query="河岸植物清冊")
            self.assertEqual(200, first.status_code)
            self.assertNotIn("previous_dataset_ids", calls[0])
            backend.plan = {"kind": "record_question"}
            self.headers["X-Search-Turn"] = "1:" + "a" * 32
            second = self.turn(query="Is the second record CSV?", version=1)
            reply = second.json()["result"]
            self.assertEqual(200, second.status_code, second.text)
            self.assertEqual(
                list(IDS[:2]), calls[1]["previous_dataset_ids"][:2]
            )
            self.assertIsNone(reply["search"])
            self.assertNotIn("plan", reply)
            self.assertNotIn("catalog_record_id", reply)
            self.assertNotIn("followup_notice", reply)
            self.assertIn("Shore maps v2025-12", reply["message"]["text"])
            self.assertEqual(
                f"{second_record['url']}/resource/{IDS[2]}",
                reply["catalog_sources"][0]["url"],
            )
            with patch.object(
                self.upstream, "eligible", return_value=True
            ) as check:
                recovered = self.client.get(
                    "/api/session", headers=self.headers
                )
            self.assertEqual(second.json(), recovered.json())
            check.assert_awaited_once_with([IDS[1]])
            del self.headers["X-Search-Turn"]
            third = self.turn(query="這份是幾月份的版本？", version=2)
            self.assertEqual(200, third.status_code, third.text)
            self.assertEqual(IDS[1], calls[2]["focused_dataset_id"])
            self.assertIn("2025-12", third.json()["result"]["message"]["text"])

    def test_the_second_one_is_the_second_card_of_the_page(self):
        backend = ConversationFixture()
        call = backend.call

        async def scored(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                scores = [5.0 - i for i in range(len(payload["passages"]))]
                return ranked_with_digests(scores)
            return await call(operation, payload, timeout)

        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )
        replies = []

        async def run(payload: dict[str, Any], *_args: Any, **_kwargs: Any):
            replies.append(
                await engine.turn(TurnRequest.model_validate(payload), "test")
            )
            return replies[-1]

        records = [result(index, 1.0) for index in range(1, 6)]
        bundle = SimpleNamespace(
            documents=records,
            by_id={row["dataset_id"]: row for row in records},
            condition_metadata={
                row["dataset_id"]: {"title": row["title"]} for row in records
            },
        )
        answers = "depositarai.api.conversation.catalog_records"
        with (
            patch.object(backend, "call", side_effect=scored),
            patch.object(self.upstream, "turn", side_effect=run),
            patch(f"{answers}.sealed_bundle", return_value=bundle),
            patch(
                f"{answers}.catalog_display_metadata",
                return_value={
                    row["dataset_id"]: {"resources": ()} for row in records
                },
            ),
        ):
            backend.plan["roles"] = {"CSV": "include"}
            shown = self.turn(query="找 CSV 的氣候資料").json()["result"]
            backend.plan = {"kind": "record_question"}
            answer = self.turn(query="第二筆是什麼格式？", version=1)
        # The first card of the search doesn't confirm the format.
        self.assertEqual(
            ["unknown", "match"],
            [card.condition_status for card in replies[0].search.cards[:2]],
        )
        cards = shown["search"]["cards"]
        self.assertEqual(
            [IDS[1], IDS[2], IDS[3], IDS[4], IDS[0]],
            [card["dataset_id"] for card in cards],
        )
        self.assertEqual([1, 2, 3, 4, 5], [card["rank"] for card in cards])
        self.assertEqual(IDS[2], replies[1].catalog_record_id)
        text = answer.json()["result"]["message"]["text"]
        self.assertIn(cards[1]["title"], text)

    def test_unsupported_notice_and_kept_conditions_reach_the_browser(self):
        backend = ConversationFixture()
        backend.plan = {
            **PLAN,
            "topic": "河岸護欄",
            "roles": {"2018 年": "include", "CSV": "include"},
        }
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )

        async def run(payload: dict[str, Any], *_keys: Any):
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        limit = "檔案大小小於 36 MB"
        with patch.object(self.upstream, "turn", side_effect=run):
            first = self.turn(query="找 2018 年河岸護欄 CSV")
            backend.plan = {"kind": "refine", "topic": None}
            second = self.turn(query=f"{limit}，保留年份", version=1)
        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual(200, second.status_code, second.text)
        initial = first.json()["result"]
        value = second.json()["result"]
        self.assertEqual("ok", value["status"], value)
        self.assertEqual(initial["state"], value["state"])
        self.assertEqual(
            initial["search"]["applied_conditions"],
            value["search"]["applied_conditions"],
        )
        self.assertEqual(
            {"start": "2018", "end": "2018"}, value["state"]["time"]
        )
        self.assertEqual(formats(["CSV"]), value["state"]["formats"])
        self.assertIn(
            f"未套用的條件：「{limit}」。目前無法依此篩選，未套用。",
            [notice["text"] for notice in value["notices"]],
        )

    def test_file_row_reply_keeps_the_last_successful_search_in_session(self):
        backend = ConversationFixture()
        backend.plan = {"kind": "new_search", "topic": "海流觀測"}
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )

        async def run(payload: dict[str, Any], *_keys: Any):
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        file = {
            "id": IDS[2],
            "name": "海流觀測",
            "format": "CSV",
            "description": "",
            "url": "https://example.test/currents.csv",
            "size": 590,
            "created": "2025-12-04",
            "last_modified": "2025-12-06",
        }
        rows = [result(index, 1.0) for index in range(1, 4)]
        titles = SimpleNamespace(
            documents=rows,
            by_id={row["dataset_id"]: row for row in rows},
            condition_metadata={
                row["dataset_id"]: {"title": row["title"]} for row in rows
            },
        )
        with (
            patch.object(self.upstream, "turn", side_effect=run),
            patch(
                "depositarai.api.conversation.catalog_records.sealed_bundle",
                return_value=titles,
            ),
            patch(
                "depositarai.api.conversation.catalog_records.catalog_display_metadata",
                return_value={
                    row["dataset_id"]: {"resources": [file]} for row in rows
                },
            ),
        ):
            first = self.turn(query="找海流觀測資料").json()["result"]
            previous_search = self.store.get(self.token).retrieval_text
            backend.calls.clear()
            backend.plan = {"kind": "record_question", "record": 1}
            backend.catalog_answer = {
                "status": "needs_file_contents",
                "citations": [],
                "order": "as_selected",
            }
            second = self.turn(query="顯示這份 CSV 的 30 到 40 列", version=1)
        self.assertEqual(200, second.status_code, second.text)
        value = second.json()["result"]
        self.assertEqual(first["state"], value["state"])
        self.assertEqual(
            MESSAGES["file_contents_unavailable"], value["message"]["text"]
        )
        self.assertIsNone(value["search"])
        self.assertEqual(
            ["scope", "conversation_plan", "conversation_catalog_answer"],
            [op for op, *_ in backend.calls],
        )
        session = self.store.get(self.token)
        self.assertTrue(session.has_previous_results)
        self.assertEqual(previous_search, session.retrieval_text)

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
        self.assertNotIn("previous_search", self.upstream.calls[-1])

    def edit(
        self,
        edit: dict[str, Any],
        version: int = 1,
        *,
        attempt: str | None = None,
        **extra: Any,
    ):
        return self.client.post(
            "/api/turn",
            headers=self.headers
            if attempt is None
            else {**self.headers, "X-Search-Turn": f"{version}:{attempt}"},
            json={"edit": edit, "version": version, **extra},
        )

    def assert_edit_error(
        self, edit: dict[str, Any], code: str, status: int = 422, **fields: Any
    ):
        response = self.edit(edit, **fields)
        self.assertEqual(status, response.status_code, response.text)
        self.assertEqual(code, response.json()["error"]["code"])

    def test_an_unchanged_search_replaces_the_one_before(self):
        backend = self.use_conversation_engine()
        self.turn(query="找氣候資料")
        backend.plan = {"kind": "refine", "topic": None}
        response = self.turn(query="改找沙丘，格式照舊", version=1)
        self.assertEqual(200, response.status_code, response.text)
        reply = response.json()
        self.assertEqual([2], reply["search_versions"])
        self.assertIn(
            "search_unchanged",
            [notice["code"] for notice in reply["result"]["notices"]],
        )

    def test_question_about_an_earlier_list_keeps_the_current_one(self):
        backend = self.use_conversation_engine()
        for version, topic in enumerate(("公車", "水質", "自行車道")):
            backend.plan = {"kind": "new_search", "topic": topic}
            reply = self.turn(query=topic, version=version)
            self.assertEqual(200, reply.status_code)
        self.assertNotIn("earlier_topics", self.upstream.calls[0])
        self.assertNotIn("earlier_topics", self.upstream.calls[1])
        session = self.store.get(self.token)
        session.focused_dataset_id = session.previous_dataset_ids[0]
        before = copy.deepcopy(session)
        backend.calls.clear()
        backend.plan = {"kind": "record_question"}
        backend.plan |= {"words": "公車的", "list": "公車"}
        shown = [ShownRecord(rank=1, dataset_id=IDS[0], title="自行車道")]
        question = "公車的第二筆是什麼資料？"
        with patch(SHOWN_RECORDS, return_value=shown):
            reply = self.turn(query=question, version=3).json()
        self.assertEqual(4, reply["version"])
        self.assertEqual([1, 2, 3], reply["search_versions"])
        result = reply["result"]
        self.assertEqual(1, result["earlier_search_version"])
        self.assertIn("公車", result["message"]["text"])
        self.assertIsNone(result["search"])
        self.assertNotIn("quotes", result)
        self.assertNotIn("catalog_sources", result)
        self.assertEqual(
            ["水質", "公車"], self.upstream.calls[-1]["earlier_topics"]
        )
        self.assertEqual(
            ["scope", "conversation_plan", "conversation_plan"],
            [op for op, *_ in backend.calls],
        )
        self.assertEqual(before.state, session.state)
        self.assertEqual(before.history, session.history)
        self.assertEqual(before.retrieval_text, session.retrieval_text)
        self.assertEqual(
            before.previous_dataset_ids, session.previous_dataset_ids
        )
        self.assertEqual(before.focused_dataset_id, session.focused_dataset_id)
        self.assertEqual(4, session.version)

    def test_restore_uses_the_saved_search_and_then_the_fresh_results(self):
        backend = self.use_conversation_engine()
        backend.plan["roles"] = {"CSV": "include"}
        first = self.turn(query="找氣候資料，只要 CSV").json()
        saved = self.store.get(self.token).state
        self.assertEqual(["CSV"], saved.formats.include)
        group = first["condition_editor"]["ids"]["formats_include"]
        second = self.edit({"op": "remove", "id": group}).json()
        self.assertEqual([1, 2], second["search_versions"])
        self.assertIsNone(second["result"]["state"]["formats"])
        status = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(200, status.status_code)
        resume = status.json()["resume"]
        self.assertEqual(2, resume["version"])
        self.assertEqual(
            [first["result"]["state"], second["result"]["state"]],
            [search["state"] for search in resume["searches"]],
        )
        self.assertNotIn("retrieval_text", str(resume))
        self.assertNotIn("cards", str(resume))

        original = backend.retrieve.side_effect
        backend.retrieve.side_effect = without_first_dataset
        edit = {"op": "restore", "version": 1}
        restored = self.edit(edit, version=2).json()
        self.assertEqual(3, restored["version"])
        self.assertEqual(first["result"]["state"], restored["result"]["state"])
        self.assertEqual(3, len(self.upstream.calls))
        session = self.store.get(self.token)
        self.assertEqual((IDS[1],), session.previous_dataset_ids)
        self.assertIsNone(session.message)
        self.assertIsNone(session.focused_dataset_id)
        self.assertIsNone(session.record_question)
        self.assertEqual(saved, session.state)
        self.assertNotIn("previous_message", self.upstream.calls[-1])
        self.assertNotIn("previous_dataset_ids", self.upstream.calls[-1])
        backend.retrieve.side_effect = original
        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {"2021 年": "include"},
        }
        later = self.turn(query="只要 2021 年", version=3).json()
        self.assertEqual(saved.topic, later["result"]["state"]["topic"])
        self.assertEqual(
            ["CSV"], later["result"]["state"]["formats"]["include"]
        )
        self.assertEqual(
            [IDS[1]], self.upstream.calls[-1]["previous_dataset_ids"]
        )

    def test_an_edited_period_keeps_its_month_and_day(self):
        self.use_conversation_engine()
        self.turn(query="找氣候資料")
        period = {"start": "2024-02", "end": "2025-03-15"}
        years = {"group": "time", "start_year": 2024, "end_year": 2025}
        added = self.edit({"op": "add", "value": {**years, "period": period}})
        self.assertEqual(200, added.status_code, added.text)
        self.assertEqual(period, added.json()["result"]["state"]["time"])
        chip = added.json()["condition_editor"]["ids"]["time"]
        widened = self.edit(
            {"op": "update", "id": chip, "value": years}, version=2
        )
        self.assertEqual(
            {"start": "2024-01-01", "end": "2025-12-31"},
            widened.json()["result"]["state"]["time"],
        )

    def test_restore_twice_and_forward(self):
        self.use_conversation_engine()
        first = self.turn(query="找氣候資料").json()
        add = {
            "op": "add",
            "value": {"group": "time", "start_year": 2021, "end_year": 2021},
        }
        second = self.edit(add).json()
        third = self.edit(
            {
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "values": ["PDF"],
                    "mode": "any",
                },
            },
            version=2,
        ).json()
        self.assertEqual([1, 2, 3], third["search_versions"])
        for version, target, expected in (
            (3, 2, second),
            (4, 1, first),
            (5, 3, third),
        ):
            reply = self.edit({"op": "restore", "version": target}, version)
            self.assertEqual(200, reply.status_code, reply.text)
            self.assertEqual(
                expected["result"]["state"], reply.json()["result"]["state"]
            )
        self.assertEqual([4, 5, 6], reply.json()["search_versions"])
        self.assert_edit_error(
            {"op": "restore", "version": 1},
            "earlier_search_unavailable",
            version=6,
        )
        self.assertEqual(6, len(self.upstream.calls))
        self.client.delete("/api/session", headers=self.headers)
        self.assert_edit_error(
            {"op": "restore", "version": 4},
            "session_expired",
            version=6,
            status=410,
        )

    def test_only_search_turns_are_available_to_restore(self):
        self.use_conversation_engine()
        self.turn()
        self.edit({"op": "repeat"})
        self.upstream.status = "rejected"
        self.upstream.reason = "off_topic"

        async def refused(payload: dict[str, Any], *keys: Any, **options: Any):
            return await FakeUpstream.turn(
                self.upstream, payload, *keys, **options
            )

        self.upstream.turn = refused
        reply = self.turn(query="寫一首詩", version=2).json()
        self.assertEqual(3, reply["version"])
        self.assertEqual([2], reply["search_versions"])
        self.assert_edit_error(
            {"op": "restore", "version": 3},
            "earlier_search_unavailable",
            version=3,
        )

    def test_restore_rejects_forged_replaced_and_unknown_versions(self):
        self.use_conversation_engine()
        self.turn()
        self.edit({"op": "repeat"})
        edit = {"op": "restore", "version": 2}
        for field in ({"state": {}}, {"retrieval_text": {}}, {"query": "水"}):
            self.assert_edit_error(
                {**edit, **field}, "invalid_condition_edit", version=2
            )
            self.assert_edit_error(
                edit, "invalid_condition_edit", version=2, **field
            )
        # "More results" of the first search took its place.
        for target in (1, 3):
            self.assert_edit_error(
                {**edit, "version": target},
                "earlier_search_unavailable",
                version=2,
            )
        self.assert_edit_error(edit, "session_changed", version=1, status=409)
        self.assertEqual(2, len(self.upstream.calls))

    def test_repeat_uses_committed_state_and_counts_as_one_turn(self):
        self.store.max_turns = 2
        self.use_conversation_engine()
        first = self.turn(query="找氣候資料")
        self.assertEqual(200, first.status_code, first.text)
        session = self.store.get(self.token)
        retrieval_text = session.retrieval_text.model_dump()
        edit = {"op": "repeat"}
        response = self.edit(edit, top_k=20)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(2, response.json()["version"])
        state = first.json()["result"]["state"]
        self.assertEqual(state, response.json()["result"]["state"])
        sent = self.upstream.calls[-1]
        self.assertEqual(
            (edit, state, 20), (sent["edit"], sent["state"], sent["top_k"])
        )
        self.assertEqual(retrieval_text, sent["retrieval_text"])
        self.assert_edit_error(edit, "turn_limit", status=410, version=2)
        self.assertEqual(2, len(self.upstream.calls))

    def rank_titles(
        self,
        backend: ConversationFixture,
        topic: str,
        scores: Mapping[str, float],
    ):
        """Find one dataset for each title and score it by its title."""
        backend.plan = {"kind": "new_search", "topic": topic}
        backend.retrieval = report(topic, count=len(scores))
        for row, title in zip(
            backend.retrieval["results"], scores, strict=True
        ):
            row["title"] = title
        answer = backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "retrieve":
                backend.retrieval["conditions"] = payload["conditions"]
            if operation != "rerank":
                return await answer(operation, payload, timeout)
            titles = [
                passage.splitlines()[0].removeprefix("Title: ")
                for passage in payload["passages"]
            ]
            return ranked_with_digests([scores[title] for title in titles])

        backend.call = call

    def titles(self, response: httpx.Response):
        self.assertEqual(200, response.status_code, response.text)
        cards = response.json()["result"]["search"]["cards"]
        return [card["title"] for card in cards]

    def test_more_results_leave_out_the_version_that_the_message_excludes(
        self,
    ):
        backend = self.use_conversation_engine(rerank_enabled=True)
        self.rank_titles(
            backend,
            "Nova documentation",
            {
                "Nova 4.2 documentation": 6.0,
                "Nova 5.0 documentation": 5.0,
                "Nova 5.0 tutorials": 4.0,
                "Nova glossary": 3.0,
            },
        )
        first = self.titles(
            self.turn(
                query="Find Nova 5.0 documentation, not 4.2 builds", top_k=2
            )
        )
        self.assertEqual(
            ["Nova 5.0 documentation", "Nova 5.0 tutorials"], first
        )
        for version in (1, 2):
            more = self.titles(self.edit({"op": "repeat"}, version, top_k=20))
            self.assertEqual([*first, "Nova glossary"], more)
        # A click starts a new list, which only the conditions select.
        years = {"group": "time", "start_year": 2020, "end_year": 2025}
        for version, edit, more in (
            (3, {"op": "add", "value": years}, {}),
            (4, {"op": "repeat"}, {"top_k": 20}),
        ):
            listed = self.titles(self.edit(edit, version, **more))
            self.assertIn("Nova 4.2 documentation", listed)

    def test_more_results_keep_the_title_that_the_message_names_first(self):
        backend = self.use_conversation_engine(rerank_enabled=True)
        named = "青溪水溫逐時觀測紀錄"
        self.rank_titles(
            backend,
            "青溪水溫",
            {"青溪水溫年報": 6.0, named: 5.0, "青溪水溫圖集": 4.0},
        )
        first = self.titles(self.turn(query=f"找《{named}》", top_k=2))
        self.assertEqual([named, "青溪水溫年報"], first)
        more = self.titles(self.edit({"op": "repeat"}, top_k=20))
        self.assertEqual([*first, "青溪水溫圖集"], more)

    def test_only_load_more_sends_the_shown_datasets(self):
        self.use_conversation_engine()
        first = self.turn(query="找氣候資料").json()["result"]["search"]
        shown = [card["dataset_id"] for card in first["cards"]]
        years = {"group": "time", "start_year": 2020, "end_year": 2025}
        for version, edit, sent in (
            (1, {"op": "repeat"}, shown),
            (2, {"op": "add", "value": years}, None),
        ):
            with self.subTest(edit=edit):
                self.assertEqual(200, self.edit(edit, version).status_code)
                self.assertEqual(
                    sent, self.upstream.calls[-1].get("previous_dataset_ids")
                )
                self.assertEqual(
                    self.upstream.calls[-1].get("previous_message"),
                    "找氣候資料" if sent else None,
                )

    def test_a_browser_cannot_set_what_an_edit_starts_from(self):
        self.assertEqual(200, self.turn().status_code)
        for field in (
            {"previous_message": "not 4.2 builds"},
            {"previous_dataset_ids": [IDS[0]]},
        ):
            for edit, extra in (
                ({"op": "repeat"}, field),
                ({"op": "repeat", **field}, {}),
            ):
                with self.subTest(edit=edit, extra=extra):
                    self.assert_edit_error(
                        edit, "invalid_condition_edit", **extra
                    )
            self.assertEqual(422, self.turn(version=1, **field).status_code)
        self.assertEqual(1, len(self.upstream.calls))

    def test_repeat_rejects_extra_fields_and_requires_a_committed_topic(self):
        edit = {"op": "repeat"}
        self.assert_edit_error(edit, "invalid_condition_edit", version=0)
        self.assertEqual(200, self.turn().status_code)
        for fields in ({"id": "extra"}, {"value": {}}, {"top_k": 20}):
            with self.subTest(fields=fields):
                self.assert_edit_error(
                    {**edit, **fields}, "invalid_condition_edit"
                )
        self.assertEqual(1, len(self.upstream.calls))
        self.assertEqual(1, self.store.get(self.token).version)

    def test_condition_ids_are_session_and_turn_bound(self):
        initial = self.turn().json()["condition_editor"]["ids"][
            "formats_include"
        ]
        other = self.store.create()
        self.store.get(other).state = self.store.get(self.token).state
        self.store.get(other).version = 1
        foreign = self.store.condition_ids(self.store.get(other))[
            "formats_include"
        ]
        for invalid in ("formats_include", "0" * 64, foreign, None):
            with self.subTest(invalid=invalid):
                self.assert_edit_error(
                    {"op": "remove", "id": invalid}, "invalid_condition_id"
                )
        self.turn(version=1)
        old = {"op": "remove", "id": initial}
        self.assert_edit_error(old, "session_changed", status=409)
        self.assert_edit_error(old, "invalid_condition_id", version=2)
        self.assertEqual(2, len(self.upstream.calls))
        self.assertEqual(2, self.store.get(self.token).version)

    def test_reconcile_a_committed_edit_with_the_original_attempt(self):
        first = self.turn()
        ids = first.json()["condition_editor"]["ids"]
        edit = {"op": "remove", "id": ids["formats_include"]}
        attempt = "a" * 32
        headers = {**self.headers, "X-Search-Turn": f"1:{attempt}"}
        initial = self.client.get("/api/session", headers=headers)
        self.assertEqual(204, initial.status_code)
        saved = self.edit(edit, attempt=attempt)
        self.assertEqual(200, saved.status_code, saved.text)
        self.assert_edit_error(
            edit, "session_changed", status=409, attempt=attempt
        )
        recovered = self.client.get("/api/session", headers=headers)
        self.assertEqual(200, recovered.status_code, recovered.text)
        self.assertEqual(saved.json(), recovered.json())
        self.assertEqual(2, len(self.upstream.calls))

    def test_recovery_cannot_label_an_old_reply_with_a_new_version(self):
        self.use_conversation_engine()
        self.headers["X-Search-Turn"] = "v2:0:" + "a" * 32
        first = self.turn()
        self.assertTrue(first.json()["result"]["search"]["cards"])

        async def eligible(_ids: Sequence[str]):
            # The other tab commits while this lookup awaits the API.
            self.headers["X-Search-Turn"] = "v2:1:" + "b" * 32
            second = await asyncio.to_thread(self.turn, version=1)
            self.assertEqual(2, second.json()["version"])
            return True

        with patch.object(self.upstream, "eligible", eligible):
            recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(409, recovered.status_code, recovered.text)
        self.assertEqual("session_changed", recovered.json()["error"]["code"])

    def test_reset_during_eligibility_check_prevents_recovery(self):
        self.use_conversation_engine()
        self.headers["X-Search-Turn"] = "v2:0:" + "a" * 32
        first = self.turn().raise_for_status()
        self.assertTrue(first.json()["result"]["search"]["cards"])

        async def eligible(_ids: Sequence[str]):
            reset = await asyncio.to_thread(
                self.client.delete, "/api/session", headers=self.headers
            )
            self.assertEqual(200, reset.status_code)
            return True

        with patch.object(self.upstream, "eligible", eligible):
            recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(410, recovered.status_code)
        self.assertEqual(recovered.json()["error"]["code"], "session_expired")

    def test_expired_snapshot_during_eligibility_keeps_only_version(self):
        self.use_conversation_engine()
        self.headers["X-Search-Turn"] = "v2:0:" + "a" * 32
        self.turn().raise_for_status()
        expires = self.store.get(self.token).reply_expires

        async def eligible(_ids: Sequence[str]):
            self.store.clock = lambda: expires
            return True

        with patch.object(self.upstream, "eligible", eligible):
            recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(
            {"status": "committed", "version": 1}, recovered.json()
        )

    def test_recovery_checks_the_current_api_eligibility(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        listing = root / eligibility.FILE_NAME
        listing.write_bytes(eligibility.encode(0, {}))
        api = ConversationHTTPFixture(self, eligibility_root=root)
        upstream = Upstream(replace(SETTINGS, key_file=api.key_file))
        self.upstream.turn = upstream.turn
        self.upstream.eligible = upstream.eligible
        transport = httpx.ASGITransport(
            app=create_api(api.settings, api.backend)
        )
        factory = httpx.AsyncClient
        self.headers["X-Search-Turn"] = "0:" + "a" * 32
        with patch(
            "depositarai.website_backend.upstream.httpx.AsyncClient",
            side_effect=lambda **kwargs: factory(
                transport=transport, **kwargs
            ),
        ):
            saved = self.turn()
            self.assertEqual(200, saved.status_code, saved.text)
            cards = saved.json()["result"]["search"]["cards"]
            selected = cards[-1]["dataset_id"]
            recovered = self.client.get("/api/session", headers=self.headers)
            self.assertEqual(saved.json(), recovered.json())

            listing.write_bytes(
                eligibility.encode(
                    1,
                    {
                        selected: {
                            "evidence": "manual",
                            "observed_at": "2026-12-05T12:00:00Z",
                        }
                    },
                )
            )
            self.assert_recovered_version_only()
            listing.unlink()
            self.assert_recovered_version_only()
        with patch.object(
            self.upstream, "eligible", side_effect=UpstreamError
        ):
            self.assert_recovered_version_only()

    def assert_recovered_version_only(self):
        recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(200, recovered.status_code, recovered.text)
        self.assertEqual(
            {"status": "committed", "version": 1}, recovered.json()
        )

    def test_only_an_unadmitted_attempt_can_run_after_a_failed_turn(self):
        self.headers["X-Search-Turn"] = "v2:0:" + "a" * 32
        initial = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(initial.status_code, 204)
        self.assertEqual(
            initial.headers["X-Search-Turn-Status"], "not_admitted"
        )
        self.upstream.error = UpstreamError(503)
        transient = self.turn()
        self.assertEqual(transient.status_code, 503)
        self.assertEqual(
            "upstream_unavailable", transient.json()["error"]["code"]
        )
        failed = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(failed.status_code, 200)
        self.assertEqual(failed.json()["status"], "failed")
        self.upstream.error = None
        repeated = self.turn()
        self.assertEqual(repeated.status_code, 409)
        self.assertEqual(repeated.json()["error"]["code"], "attempt_failed")
        self.assertEqual(len(self.upstream.calls), 1)
        self.headers["X-Search-Turn"] = "v2:0:" + "b" * 32
        self.assertEqual(self.turn().json()["version"], 1)
        self.assertEqual(len(self.upstream.calls), 2)

    def test_mixed_years_and_formats_get_a_notice_without_choices(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            "kind": "new_search",
            "topic": "水質",
            "roles": {
                "2023 年": "include",
                "PDF": "include",
                "2024 年": "include",
                "CSV": "include",
            },
        }
        response = self.turn(
            query="同時查 2023 年的水質 PDF 和 2024 年的水質 CSV"
        )
        self.assertEqual(200, response.status_code, response.text)
        value = response.json()
        self.assertNotIn("choices", value["condition_editor"])
        self.assertIsNone(value["result"]["state"]["time"])
        self.assertEqual(
            formats(["PDF", "CSV"]), value["result"]["state"]["formats"]
        )
        self.assertEqual(
            ["未套用的條件：2023 年、2024 年。"],
            [notice["text"] for notice in value["result"]["notices"]],
        )
        self.assertEqual(
            value["result"]["notices"][0]["code"], "conditions_omitted"
        )
        self.assert_edit_error(
            {"op": "choose", "id": "a" * 64}, "invalid_condition_edit"
        )

    def test_condition_edit_does_not_accept_client_state_or_arbitrary_values(
        self,
    ):
        ids = self.turn().json()["condition_editor"]["ids"]
        add = {
            "op": "add",
            "value": {
                "group": "time",
                "start_year": 2024,
                "end_year": 2024,
            },
        }
        for fields in (
            {"query": "氣候"},
            {"state": {"topic": "水質"}},
            {"retrieval_text": {"query": "水質"}},
        ):
            self.assert_edit_error(add, "invalid_condition_edit", **fields)
        for value in (
            {"group": "time", "start_year": "2024", "end_year": 2024},
            {"group": "time", "start_year": 1599, "end_year": None},
            {"group": "formats_exclude", "values": ["WEBP"]},
            {"group": "formats_exclude", "values": ["CSV"]},
            {"group": "extensions_exclude", "values": ["rar"]},
        ):
            self.assert_edit_error(
                {"op": "add", "value": value}, "invalid_condition_edit"
            )
        self.assert_edit_error(
            {
                "op": "update",
                "id": ids["formats_include"],
                "value": add["value"],
            },
            "invalid_condition_id",
        )
        self.assertEqual(1, len(self.upstream.calls))
        self.assertEqual(1, self.store.get(self.token).version)

    def test_format_tool_exposes_and_applies_catalog_heic(self):
        self.use_conversation_engine()
        first = self.turn(query="查水質影像")
        self.assertEqual(200, first.status_code, first.text)
        tools = first.json()["condition_editor"]
        self.assertIn("HEIC", tools["formats"])
        response = self.edit(
            {
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "mode": "any",
                    "values": ["HEIC"],
                },
            }
        )
        self.assertEqual(200, response.status_code, response.text)
        search = response.json()["result"]["search"]
        self.assertEqual(
            {"mode": "any", "include": ["HEIC"], "exclude": []},
            search["applied_conditions"]["formats"],
        )

    def test_bare_time_browses_in_the_browser(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        backend.plan = {
            "kind": "new_search",
            "topic": None,
            "roles": {"去年": "include"},
        }
        with patch(
            "depositarai.api.conversation.execute.periods.sealed_bundle",
            return_value=browse_bundle(),
        ):
            reply = self.reference_turn("去年", 0)
        self.assertEqual("none", reply.reason)
        self.assertEqual([], reply.notices)
        self.assertEqual("", reply.state.topic)
        self.assertEqual(
            "2025-01-01", reply.search.applied_conditions.time.start
        )
        self.assertEqual(
            "2025-12-31", reply.search.applied_conditions.time.end
        )
        self.assertEqual(reply.state, self.store.get(self.token).state)
        self.assertEqual(
            ["scope", "conversation_plan"], [op for op, _, _ in backend.calls]
        )

    def test_a_subject_after_browsing_keeps_the_conditions(self):
        backend = self.use_conversation_engine()
        self.enterContext(
            patch(
                "depositarai.api.conversation.execute.periods.sealed_bundle",
                return_value=browse_bundle(),
            )
        )
        backend.plan = {
            "kind": "new_search",
            "topic": None,
            "roles": {"PDF": "include", "2020 年": "include"},
        }
        first = self.reference_turn("PDF、2020 年", 0)
        self.assertTrue(first.state.browse)
        topic = "外海湧浪紀錄"
        backend.plan = {"kind": "refine", "topic": topic}
        backend.calls.clear()
        second = self.reference_turn(topic, 1)
        self.assertFalse(second.state.browse)
        self.assertEqual(topic, second.state.topic)
        self.assertEqual(first.state.formats, second.state.formats)
        self.assertEqual(first.state.time, second.state.time)
        self.assertEqual([], second.notices)
        (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual(topic, payload["query"])
        self.assertEqual(formats(["PDF"]), payload["conditions"]["formats"])
        self.assertEqual(
            {"start": "2020-01-01", "end": "2020-12-31"},
            payload["conditions"]["time"],
        )

    def test_shown_results_coverage_edit_recovers_scope_and_keeps_safety(self):
        backend = self.use_conversation_engine()
        query = "Set the coverage to October 2024 through 2017 instead"
        for verdict in ("search", "out_of_scope", "unsafe"):
            with self.subTest(verdict=verdict):
                backend.scope = {"decision": "search"}
                original = self.start_reference_session(backend, "CSV")
                backend.plan = {
                    "kind": "refine",
                    "topic": None,
                    "roles": {"October 2024 through 2017": "include"},
                }
                backend.calls.clear()
                backend.scope = {"decision": verdict}
                if verdict == "unsafe":
                    result = self.reference_turn(query, 1, "rejected")
                    self.assertEqual("unsafe", result.reason)
                    self.assertEqual(original, result.state)
                    self.assertEqual(
                        REFUSAL_CALLS, [op for op, *_ in backend.calls]
                    )
                else:
                    self.assert_shown_coverage_edit(
                        backend, query, original, []
                    )

    def test_shown_results_coverage_edit_applies_trailing_file_exclusion(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {
                "October 2024 through 2017": "include",
                "PDF": "exclude",
            },
        }
        backend.calls.clear()
        self.assert_shown_coverage_edit(
            backend,
            "For these results, set October 2024 through 2017 and exclude PDF",
            original,
            ["PDF"],
        )

    def test_shown_range_edit_applies_suffix_without_replacing_search(self):
        backend = self.use_conversation_engine()
        for tail, includes, excludes in (
            ("keep .tsv", ["tsv"], []),
            ("exclude .pdf", [], ["pdf"]),
        ):
            with self.subTest(tail=tail):
                original = self.start_reference_session(backend, "CSV")
                backend.plan = {
                    "kind": "refine",
                    "topic": None,
                    "roles": {
                        "October 2024 through 2017": "include",
                        "2": "include" if includes else "exclude",
                    },
                }
                backend.calls.clear()
                reply = self.reference_turn(
                    f"Change the date range to October 2024 through 2017 "
                    f"and {tail}",
                    1,
                )
                self.assertEqual(original.topic, reply.state.topic)
                self.assertEqual(original.formats, reply.state.formats)
                expected = formats(includes, exclude=excludes)
                self.assertIsNotNone(reply.state.extensions)
                self.assertEqual(expected, reply.state.extensions.model_dump())
                self.assertEqual(
                    ["已改為 2017 年～2024 年 10 月。"], reply.notices
                )
                (payload,) = [
                    p for op, p, _ in backend.calls if op == "retrieve"
                ]
                self.assertEqual(original.topic, payload["query"])
                self.assertEqual(
                    {
                        "time": {"start": "2017-01-01", "end": "2024-10-31"},
                        "formats": original.formats.model_dump(),
                        "extensions": expected,
                    },
                    payload["conditions"],
                )

    def assert_shown_coverage_edit(
        self,
        backend: ConversationFixture,
        query: str,
        original: SearchState,
        excluded: Sequence[str],
    ):
        result = self.reference_turn(query, 1)
        self.assertTrue(self.upstream.calls[-1]["previous_dataset_ids"])
        self.assertEqual(original.topic, result.state.topic)
        expected_files = formats(["CSV"], exclude=["ZIP", *excluded])
        self.assertEqual(expected_files, result.state.formats.model_dump())
        applied = result.search.applied_conditions
        self.assertEqual(expected_files, applied.formats.model_dump())
        bounds = {"start": "2017-01-01", "end": "2024-10-31"}
        self.assertEqual(
            {"start": "2017", "end": "2024-10"}, result.state.time.model_dump()
        )
        self.assertEqual(bounds, applied.time.model_dump(include=set(bounds)))
        self.assertEqual(["已改為 2017 年～2024 年 10 月。"], result.notices)
        (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual(original.topic, payload["query"])
        self.assertEqual(bounds, payload["conditions"]["time"])
        self.assertEqual(expected_files, payload["conditions"]["formats"])

    def test_search_anyway_reuses_only_the_refused_query(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        backend.plan = {
            **PLAN,
            "topic": "潮位觀測",
            "roles": {"CSV": "include"},
        }
        query = "找潮位觀測,只要 CSV"
        first = self.turn(query=query)
        self.assertEqual(200, first.status_code, first.text)
        refusal = first.json()["result"]
        self.assertEqual("rejected", refusal["status"])
        self.assertEqual(MESSAGES["off_topic"], refusal["message"]["text"])
        token = refusal["search_anyway"]

        for other in ("河川水位", "水" * 513):
            with self.subTest(other=other[:10]):
                refused = self.turn(
                    query=other, version=1, search_anyway=token
                )
                self.assertEqual(422, refused.status_code, refused.text)
        self.assertEqual(REFUSAL_CALLS, [op for op, _, _ in backend.calls])

        forced = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(200, forced.status_code, forced.text)
        result = forced.json()["result"]
        self.assertEqual("ok", result["status"])
        self.assertTrue(result["search"]["cards"])
        self.assertEqual(formats(["CSV"]), result["state"]["formats"])
        self.assertEqual(
            [query, query],
            [data["query"] for op, data, _ in backend.calls if op == "scope"],
        )
        self.assertNotIn(
            "scope_override",
            next(
                data
                for op, data, _ in backend.calls
                if op == "conversation_plan"
            ),
        )
        self.assertNotIn("search_anyway", result)

    def test_search_anyway_keeps_the_first_decision_about_storing(self):
        for asks_for, decision in (
            ("distress", "search"),
            ("maybe", "out_of_scope"),
            ("nothing", "out_of_scope"),
        ):
            with self.subTest(asks_for=asks_for):
                self.setUp()
                backend = self.use_conversation_engine()
                backend.scope = {"decision": decision}
                backend.opinion = {"asks_for": asks_for}
                backend.plan = {**PLAN, "topic": "潮位觀測"}
                first = self.turn(query="潮位觀測").json()
                backend.scope = {"decision": "unsafe"}
                backend.opinion = {"asks_for": "data"}
                forced = self.turn(
                    query="潮位觀測",
                    version=first["version"],
                    search_anyway=first["result"]["search_anyway"],
                )
                self.assertEqual("ok", forced.json()["result"]["status"])
                # The API then stores the words only if this is true.
                self.assertEqual(
                    asks_for == "nothing",
                    self.upstream.calls[-1].get("judged", False),
                )

    def test_a_search_goes_on_after_a_message_of_distress(self):
        backend = self.use_conversation_engine()
        backend.plan = {**PLAN, "topic": "潮位"}
        self.assertEqual(1, self.turn(query="潮位").json()["version"])
        session = self.store.get(self.token)
        session.record_question = "這份檔案有多大？"
        session.overview, session.overview_version = "summary", 1
        before = copy.deepcopy(vars(session))
        self.assertTrue(before["has_previous_results"])
        backend.opinion = {"asks_for": "distress"}
        self.headers["X-Search-Turn"] = "1:" + "c" * 32
        reply = self.turn(query="測試訊息", version=1).json()
        self.assertEqual("distress", reply["result"]["message"]["code"])
        self.assertEqual(1, reply["version"])
        self.assertNotIn("search_anyway", reply["result"])
        self.assertNotIn("interaction", reply)
        after = vars(self.store.get(self.token))
        moving = {
            "expires",
            "last_seen",
            "busy",
            "upstream_busy",
            "help_reply",
            "help_expires",
        }
        self.assertEqual(
            {k: v for k, v in before.items() if k not in moving},
            {k: v for k, v in after.items() if k not in moving},
        )
        lost = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(reply, lost.json())
        self.assertEqual(
            204,
            self.client.get("/api/session", headers=self.headers).status_code,
        )

    def test_search_anyway_rejects_a_stale_refusal(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        normal = self.turn(query=query, version=1)
        self.assertEqual(200, normal.status_code, normal.text)
        self.assertEqual("rejected", normal.json()["result"]["status"])
        self.assertNotEqual(token, normal.json()["result"]["search_anyway"])
        for version, status in ((1, 409), (2, 422)):
            reply = self.turn(
                query=query, version=version, search_anyway=token
            )
            self.assertEqual(status, reply.status_code, reply.text)
        self.assertEqual(REFUSAL_CALLS * 2, [op for op, _, _ in backend.calls])

    def test_search_anyway_stays_until_the_first_search(self):
        backend = self.use_conversation_engine()
        backend.plan = {**PLAN, "topic": "潮位觀測"}
        backend.scope = {"decision": "out_of_scope"}
        self.turn(query="潮位")
        query = "潮位觀測"
        refusal = self.turn(query=query, version=1).json()["result"]
        forced = self.turn(
            query=query, version=2, search_anyway=refusal["search_anyway"]
        )
        self.assertEqual("ok", forced.json()["result"]["status"])
        later = self.turn(query="謝謝", version=3).json()["result"]
        self.assertEqual("off_topic", later["message"]["code"])
        self.assertNotIn("search_anyway", later)

    def test_search_anyway_cannot_retry_an_unsafe_refusal(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        self.headers.pop("Authorization")
        other = self.client.post("/api/session", json={}, headers=self.headers)
        self.headers["Authorization"] = "Bearer " + other.json()["token"]
        backend.scope = {"decision": "unsafe"}
        unsafe = self.turn(query=query)
        self.assertEqual(200, unsafe.status_code, unsafe.text)
        self.assertEqual(
            MESSAGES["unsafe"], unsafe.json()["result"]["message"]["text"]
        )
        self.assertNotIn("search_anyway", unsafe.json()["result"])
        reply = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(422, reply.status_code, reply.text)
        self.assertEqual(REFUSAL_CALLS * 2, [op for op, _, _ in backend.calls])

    def test_a_forbidden_message_has_no_search_anyway(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        backend.opinion = {"asks_for": "forbidden"}
        result = self.turn(query="鄰居的薪水").json()["result"]
        self.assertEqual("unsafe", result["message"]["code"])
        self.assertNotIn("search_anyway", result)

    def test_search_anyway_checks_unsafe_again_before_retrieval(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        backend.scope = {"decision": "unsafe"}
        forced = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(200, forced.status_code, forced.text)
        result = forced.json()["result"]
        self.assertEqual("rejected", result["status"])
        self.assertEqual(MESSAGES["unsafe"], result["message"]["text"])
        self.assertEqual("unsafe", result["message"]["code"])
        self.assertNotIn("search_anyway", result)
        self.assertEqual(REFUSAL_CALLS * 2, [op for op, _, _ in backend.calls])

    def test_a_second_opinion_shows_results_instead_of_a_refusal(self):
        """An unsafe refusal has no button, so only this lets it search."""
        backend = self.use_conversation_engine()
        backend.opinion = {"asks_for": "data"}
        backend.plan = {**PLAN, "topic": "酒駕取締件數"}
        for version, decision in enumerate(("out_of_scope", "unsafe")):
            with self.subTest(decision=decision):
                backend.scope = {"decision": decision}
                reply = self.turn(query="酒駕取締件數", version=version)
                self.assertEqual(200, reply.status_code, reply.text)
                result = reply.json()["result"]
                self.assertEqual("ok", result["status"])
                self.assertTrue(result["search"]["cards"])
                self.assertEqual("酒駕取締件數", result["state"]["topic"])
                self.assertNotIn("search_anyway", result)

    def test_search_anyway_preserves_planner_unsafe(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        backend.plan = {"kind": "unsafe", "topic": query}
        forced = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(200, forced.status_code, forced.text)
        self.assertEqual(
            MESSAGES["unsafe"], forced.json()["result"]["message"]["text"]
        )
        calls = [op for op, _, _ in backend.calls]
        self.assertEqual([*REFUSAL_CALLS, "scope", "conversation_plan"], calls)

    def test_search_anyway_waits_for_a_scope_slot(self):
        settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused")
        )
        engine = ConversationEngine(settings, ConversationFixture())
        with (
            patch.object(FairQueue, "claim", side_effect=Busy("full")),
            patch.object(engine.search, "plain_search") as plain,
        ):
            with self.assertRaises(Busy):
                asyncio.run(
                    engine.turn(
                        TurnRequest(query="初任薪資", scope_override=True),
                        "scope-slot-test",
                    )
                )
        plain.assert_not_called()

    def test_error_does_not_advance_or_poison_state(self):
        self.upstream.error = UpstreamError()
        self.assertEqual(self.turn().status_code, 503)
        item = self.store.get(self.token)
        self.assertEqual(item.version, 0)
        self.assertFalse(item.busy)
        self.assertEqual(item.state.topic, "")

    def test_excess_format_mentions_are_omitted_and_not_stored(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "JSON")
        backend.calls.clear()
        backend.plan = {"kind": "refine", "topic": "河川"}
        reply = self.reference_turn("列出河川資料。" + "PDF。" * 33, 1)
        self.assertEqual(original, reply.state)
        self.assertIn("PDF", "".join(reply.notices))
        backend.plan = {**PLAN, "topic": "河川水質", "roles": {"PDF": "also"}}
        reply = self.reference_turn("找河川水質 PDF 資料", 2)
        self.assertEqual(["PDF"], reply.state.formats.include)

    def use_conversation_engine(self, **settings: Any):
        clock = patch(
            "depositarai.website_backend.app.utc_now",
            return_value="2026-09-18T00:00:00Z",
        )
        clock.start()
        self.addCleanup(clock.stop)
        backend = ConversationFixture()
        engine = ConversationEngine(
            Settings(
                "a" * 40,
                "b" * 64,
                Path("/catalog"),
                Path("/unused"),
                **settings,
            ),
            backend,
        )

        async def turn(
            payload: dict[str, Any],
            client: str | None = None,
            network: str | None = None,
            session: ScoreCacheSessionKey | None = None,
        ):
            self.upstream.calls.append(payload)
            model = ConditionEditRequest if "edit" in payload else TurnRequest
            return await engine.turn(
                model.model_validate(payload),
                "reference",
                client,
                network,
                session,
            )

        self.upstream.turn = turn
        return backend

    @patch.object(FacetLabels, "supports_place", True)
    @patch.object(FacetLabels, "supports_place", True)
    def test_place_choice_belongs_to_the_current_search(self):
        backend = self.use_conversation_engine(rerank_enabled=True)
        backend.plan = {
            **PLAN,
            "topic": "道路",
            "roles": {
                "中正區": "include",
                "2022 年": "include",
                "CSV": "include",
            },
        }
        first = self.turn(query="找中正區附近 2022 年的道路，只要 CSV")
        self.assertEqual(200, first.status_code, first.text)
        result = first.json()["result"]
        self.assertNotIn("place_choices", result["state"])
        notice = next(
            n for n in result["notices"] if n["code"] == "ambiguous_place"
        )
        self.assertEqual(["10017010", "63000050"], notice["params"]["codes"])
        value = {"group": "place_choice", "name": "中正區", "code": "63000050"}
        for wrong in (
            {"code": "63000030"},
            {"name": "東區"},
            {"area": "county:63000050"},
        ):
            self.assert_edit_error(
                {"op": "add", "value": value | wrong},
                "invalid_condition_edit",
            )
        self.assertEqual(1, len(self.upstream.calls))
        backend.calls.clear()
        edit = {"op": "add", "value": value}
        reply = self.edit(edit)
        self.assertEqual(200, reply.status_code, reply.text)
        changed = reply.json()["result"]
        state = changed["state"]
        self.assertEqual("道路", state["topic"])
        self.assertEqual("near:63000050", state["place"])
        self.assertEqual(result["state"]["time"], state["time"])
        self.assertEqual(["CSV"], state["formats"]["include"])
        self.assertEqual(
            state["place"], changed["search"]["applied_conditions"]["place"]
        )
        self.assertEqual(
            ["retrieve", "rerank"],
            [op for op, *_ in backend.calls if op != "condition_states"],
        )
        self.assertFalse(
            any(op.startswith("conversation_") for op, *_ in backend.calls)
        )
        self.assert_edit_error(edit, "invalid_condition_edit", version=2)

    def test_preference_chip_round_trips_and_removes_without_filtering(self):
        with patch.object(FacetLabels, "supports_place", True):
            backend = self.use_conversation_engine()
            self.assert_preference_session(backend)

    def assert_preference_session(self, backend: ConversationFixture):
        self.token = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token
        topic = "coastal erosion"
        preference = f"prefer:{10002}"
        backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": {"Yilan County": "include"},
        }
        first = self.reference_turn("Find Yilan County coastal erosion", 0)
        self.assertEqual(preference, first.state.place)
        self.assertEqual(preference, first.search.applied_conditions.place)
        self.assertIsNone(first.search.parsed_conditions.place)
        self.assertTrue(
            all(
                card.condition_status == "not_checked"
                for card in first.search.cards
            )
        )
        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {"CSV": "include"},
        }
        second = self.reference_turn("只要 CSV", 1)
        self.assertEqual(preference, second.state.place)
        self.assertEqual(preference, second.search.applied_conditions.place)
        self.assertTrue(
            all(
                "place" not in payload["conditions"]
                for op, payload, _ in backend.calls
                if op in {"retrieve", "condition_states"}
            )
        )
        tools = self.store.get(self.token)
        ids = self.store.condition_ids(tools)
        removed = self.edit({"op": "remove", "id": ids["place"]}, version=2)
        self.assertEqual(200, removed.status_code, removed.text)
        self.assertNotIn("place", removed.json()["result"]["state"])

    def test_catalog_followups_preserve_toolbar_conditions(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        vocab = {
            "publisher": frozenset({"海岸研究中心"}),
            "data_type": frozenset({"影像"}),
            "language": frozenset({"英文"}),
        }
        with patch.object(
            EditConditions, "catalog_values", return_value=vocab
        ) as catalog:
            edited = self.edit(
                {
                    "op": "add",
                    "value": {
                        "group": "publisher_include",
                        "values": ["海岸研究中心"],
                    },
                }
            )
        self.assertEqual(200, edited.status_code, edited.text)
        catalog.assert_awaited_once()
        applied = self.store.get(self.token).state
        self.assertEqual(original.time, applied.time)
        self.assertEqual(original.formats, applied.formats)
        self.assertEqual(["海岸研究中心"], applied.publisher.include)

        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {"英文資料": "include"},
        }
        reply = self.reference_turn("只要英文資料，不要海岸研究中心的", 2)
        self.assertEqual(applied.publisher, reply.state.publisher)
        self.assertEqual(applied.time, reply.state.time)
        self.assertEqual(applied.formats, reply.state.formats)
        self.assertEqual(["eng"], reply.state.language.include)
        self.assertEqual(reply.state, self.store.get(self.token).state)
        # The filter still asks for the publisher that the message refuses.
        self.assertEqual(["未套用的條件：排除 海岸研究中心。"], reply.notices)

    def reference_turn(self, query: str, version: int, status: str = "ok"):
        response = self.client.post(
            OPERATOR_PREFIX + "/api/turn",
            json={"query": query, "version": version},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["version"], version + 1)
        result = BrowserTurnResponse.model_validate(value["result"])
        self.assertEqual(result.status, status, result.message)
        return result

    def start_reference_session(
        self, backend: ConversationFixture, format_name: str
    ):
        self.token = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {
                "2021 年": "include",
                format_name: "include",
                "ZIP": "exclude",
            },
        }
        return self.reference_turn(
            f"找 2021 年的河川水質資料，只要 {format_name}，不要 ZIP", 0
        ).state

    def test_a_reference_to_an_earlier_choice_changes_no_condition(self):
        backend = self.use_conversation_engine()
        state = self.start_reference_session(backend, "JSON")
        for version, query in enumerate(
            ("改回上一版吧！", "第一個就好", "剛剛那個選項"), 1
        ):
            with self.subTest(query=query):
                backend.plan = {"kind": "clarify", "topic": query}
                reply = self.reference_turn(
                    query, version, "clarification_required"
                )
                self.assertEqual(state, reply.state)
                self.assertEqual(state, self.store.get(self.token).state)

    def test_dated_format_alternatives_search_both_subjects(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            "kind": "new_search",
            "topic": "水質 空氣品質",
            "roles": {
                "2020 年": "include",
                "CSV": "include",
                "2023 年": "include",
                "PDF": "include",
            },
        }
        reply = self.reference_turn(
            "找 2020 年的水質資料，格式限 CSV；"
            "或者找 2023 年的空氣品質資料，格式限 PDF",
            0,
        )
        self.assertEqual(SearchState(topic="水質 空氣品質"), reply.state)
        self.assertEqual(
            ["未套用的條件：2020 年、CSV、2023 年、PDF。"], reply.notices
        )

    def test_time_repair_or_omission_applies_the_stated_format_in_one_turn(
        self,
    ):
        backend = self.use_conversation_engine()
        for wording, year, last_year, notice in (
            ("2025 年到 2020 年", "2020", "2025", "已改為"),
            ("108 年", "2019", "2019", "換算為西元"),
            ("最近", None, None, "未套用的條件：最近。"),
        ):
            with self.subTest(wording=wording):
                self.start_reference_session(backend, "PDF")
                backend.calls.clear()
                backend.plan = {
                    **PLAN,
                    "topic": "河川水質",
                    "roles": {wording: "include", "CSV": "also"},
                }
                reply = self.reference_turn(
                    f"找 {wording}的河川水質，只要 CSV", 1
                )
                self.assertEqual(["CSV"], reply.state.formats.include)
                self.assertIn(notice, "".join(reply.notices))
                applied = reply.search.applied_conditions
                self.assertEqual(["CSV"], applied.formats.include)
                if year:
                    self.assertEqual(f"{year}-01-01", applied.time.start)
                    self.assertEqual(f"{last_year}-12-31", applied.time.end)
                else:
                    self.assertIsNone(applied.time)

    def test_mixed_coverage_edit_applies_reversed_dates_and_suffixes(self):
        backend = self.use_conversation_engine()
        previous = self.start_reference_session(backend, "CSV")
        session = self.store.get(self.token)
        backend.scope = {"decision": "out_of_scope"}
        backend.plan = {
            "kind": "refine",
            "roles": {
                "2022年6月回溯至2016年": "include",
                ".tab": "include",
                ".svg": "exclude",
                ".dat": "topic",
            },
        }

        reply = self.reference_turn(
            "把期間改成2022年6月回溯至2016年，加入 .tab，略過 .svg；優先 .dat",
            1,
        )
        self.assertEqual(previous.topic, reply.state.topic)
        self.assertEqual(previous.formats, reply.state.formats)
        self.assertEqual("2016", reply.state.time.start)
        self.assertEqual("2022-06", reply.state.time.end)
        self.assertEqual(["tab"], reply.state.extensions.include)
        self.assertEqual(["svg"], reply.state.extensions.exclude)
        applied = reply.search.applied_conditions
        self.assertEqual(reply.state.formats, applied.formats)
        self.assertEqual(reply.state.extensions, applied.extensions)
        self.assertIn(".dat", "".join(reply.notices))
        self.assertEqual(reply.state, session.state)

    def test_half_year_follows_dates_and_formats_that_cannot_be_paired(self):
        backend = self.use_conversation_engine()
        state = self.start_reference_session(backend, "CSV")
        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {
                "2020年": "include",
                "CSV": "only",
                "2023年": "include",
                "PDF": "only",
            },
        }
        reply = self.reference_turn("2020年的CSV或2023年的PDF", 1)
        self.assertEqual(state, reply.state)
        self.assertEqual(
            ["未套用的條件：2020年、CSV、2023年、PDF。"], reply.notices
        )
        self.assert_half_year_answer(backend, 2, state)

    def assert_half_year_answer(
        self, backend: ConversationFixture, version: int, state: SearchState
    ):
        backend.calls.clear()
        backend.plan["roles"] = {"2024年上半年": "include"}
        reply = self.reference_turn("2024年上半年", version)
        self.assertEqual(
            {
                **state.model_dump(),
                "time": {"start": "2024-01", "end": "2024-06"},
            },
            reply.state.model_dump(),
        )
        self.assertEqual(reply.state, self.store.get(self.token).state)
        self.assertEqual(
            [
                {
                    "time": {"start": "2024-01-01", "end": "2024-06-30"},
                    "formats": state.formats.model_dump(),
                }
            ],
            [
                p["conditions"]
                for op, p, _ in backend.calls
                if op == "retrieve"
            ],
        )

    def test_half_year_keeps_the_new_topic_and_its_conditions(self):
        backend = self.use_conversation_engine()
        self.start_reference_session(backend, "CSV")
        backend.plan = {
            **PLAN,
            "topic": "空氣品質",
            "roles": {"112年": "include", "JSON": "also"},
        }
        chosen = self.reference_turn(
            "找112年的空氣品質資料，只要JSON", 1
        ).state
        self.assertEqual("空氣品質", chosen.topic)
        self.assertEqual(["JSON"], chosen.formats.include)
        self.assertEqual("2023", chosen.time.start)
        self.assert_half_year_answer(backend, 2, chosen)

    def test_disjoint_period_addition_does_not_drop_a_readable_format_edit(
        self,
    ):
        backend = self.use_conversation_engine()
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {
                "2010 到 2015 年": "include",
                "PDF": "include",
                "ZIP": "exclude",
            },
        }
        committed = self.reference_turn(
            "找 2010 到 2015 年的河川水質，只要 PDF，不要 ZIP", 0
        ).state
        backend.plan = {
            "kind": "refine",
            "roles": {"2017 年": "unsure", "CSV": "only"},
        }
        first = self.reference_turn("再加上 2017 年，格式改成 CSV", 1)
        self.assertEqual(committed.time, first.state.time)
        self.assertEqual(["CSV"], first.state.formats.include)
        self.assertEqual(["ZIP"], first.state.formats.exclude)
        self.assertIn("2017", "".join(first.notices))
        backend.plan = {
            "kind": "refine",
            "roles": {"2010 年到 2017 年": "include", "CSV": "only"},
        }
        reply = self.reference_turn("改為 2010 年到 2017 年，格式限 CSV", 2)
        self.assertEqual("2017", reply.state.time.end)
        self.assertEqual(["CSV"], reply.state.formats.include)

    def assert_retrieval_dates(
        self, backend: ConversationFixture, start: str, end: str
    ):
        sent = [
            payload["conditions"]["time"]
            for op, payload, _ in backend.calls
            if op == "retrieve"
        ]
        self.assertEqual([{"start": start, "end": end}], sent)

    def test_previous_fiscal_year_searches_the_complete_calendar_year(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {"上一年度": "include"},
        }
        reply = self.reference_turn("找上一年度的河川水質資料", 0)

        self.assertEqual(reply.reason, "none")
        self.assertIsNotNone(reply.search)
        self.assertEqual(
            reply.state.time.model_dump(), {"start": "2025", "end": "2025"}
        )
        self.assertEqual(self.store.get(self.token).state, reply.state)
        self.assert_retrieval_dates(backend, "2025-01-01", "2025-12-31")

    def test_quoted_fiscal_year_reaches_retrieval(self):
        backend = self.use_conversation_engine()
        self.start_reference_session(backend, "CSV")
        backend.calls.clear()
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {"1": "include"},
        }
        reply = self.reference_turn("河川水質資料，時間只限「今年度」", 1)

        self.assertIsNotNone(reply.search)
        self.assertEqual(
            reply.state.time.model_dump(), {"start": "2026", "end": "2026"}
        )
        self.assertEqual(self.store.get(self.token).state, reply.state)
        self.assert_retrieval_dates(backend, "2026-01-01", "2026-12-31")

    def test_followups_after_a_dropped_disjoint_period(self):
        backend = self.use_conversation_engine()
        period = {"start": "2010", "end": "2015"}
        topic = "森林調查"
        csv_json = formats(["CSV", "JSON"], mode="all")
        cases = (
            ("找森林調查資料", {}, None, None),
            (
                "只要 2010 到 2015 年",
                {"2010 到 2015 年": "include"},
                period,
                None,
            ),
            ("也要 2020 年", {"2020 年": "unsure"}, period, None),
            (
                "改成 CSV 和 JSON 都要",
                {"CSV": "include", "JSON": "include"},
                period,
                csv_json,
            ),
            ("取消時間限制", {"取消時間限制": "remove"}, None, csv_json),
        )
        for version, (query, roles, interval, files) in enumerate(cases):
            with self.subTest(query=query):
                backend.plan = {
                    "kind": "refine" if version else "new_search",
                    "topic": None if version else topic,
                    "roles": roles,
                }
                backend.calls.clear()
                reply = self.reference_turn(query, version)
                expected = SearchState(
                    topic=topic, time=interval, formats=files
                )
                self.assertEqual(expected, reply.state)
                session = self.store.get(self.token)
                self.assertEqual(expected, session.state)
                sent = [
                    payload["conditions"]
                    for operation, payload, _ in backend.calls
                    if operation == "retrieve"
                ]
                if version == 2:
                    self.assertIn("2020", "".join(reply.notices))
                days = {"start": "2010-01-01", "end": "2015-12-31"}
                conditions = {"time": interval and days, "formats": files}
                conditions = {k: v for k, v in conditions.items() if v}
                self.assertEqual([conditions], sent)
                self.assert_applied_conditions(conditions, reply.search)

    def assert_applied_conditions(
        self, expected: Mapping[str, Any], search: RetrievalResponse
    ):
        applied = search.applied_conditions
        files = applied and applied.formats
        self.assertEqual(expected.get("formats"), files and files.model_dump())
        time = applied and applied.time
        self.assertEqual(
            expected.get("time"),
            time and {"start": time.start, "end": time.end},
        )

    def test_dropped_period_keeps_explicit_format_replacements(self):
        backend = self.use_conversation_engine()
        for edit, mode, values in (
            ("格式改成 CSV 或 JSON", "any", ["CSV", "JSON"]),
            ("改成 CSV", "any", ["CSV"]),
            ("改成 CSV 和 JSON 都要", "all", ["CSV", "JSON"]),
        ):
            with self.subTest(edit=edit):
                previous = self.start_reference_session(backend, "PDF")
                backend.plan = {
                    "kind": "refine",
                    "roles": {"2015 年": "unsure"},
                }
                omitted = self.reference_turn("也要 2015 年", 1)
                self.assertEqual(previous.time, omitted.state.time)
                self.assertIn("2015", "".join(omitted.notices))
                backend.calls.clear()
                backend.plan = {
                    "kind": "refine",
                    "roles": dict.fromkeys(
                        set(values) & {"CSV", "JSON"}, "only"
                    ),
                }
                reply = self.reference_turn(edit, 2)
                files = formats(values, mode=mode, exclude=["ZIP"])
                self.assertEqual(previous.time, reply.state.time)
                self.assertEqual(files, reply.state.formats.model_dump())
                self.assertEqual(
                    [
                        {
                            "time": {
                                "start": "2021-01-01",
                                "end": "2021-12-31",
                            },
                            "formats": files,
                        }
                    ],
                    [
                        p["conditions"]
                        for op, p, _ in backend.calls
                        if op == "retrieve"
                    ],
                )
                session = self.store.get(self.token)
                self.assertEqual(reply.state, session.state)

    def test_time_queries_use_expected_retrieval_dates(self):
        cases = (
            (
                "river quality between 2022-01-01 and 2023-12-31",
                {"1": "include"},
                "river quality",
                "2022-01-01",
                "2023-12-31",
            ),
            (
                "第一季",
                {"第一季": "include"},
                None,
                "2021-01-01",
                "2021-03-31",
            ),
            (
                "找 2024 年「本年度績效」計畫的資料",
                {"2024 年": "include", "本年度": "topic"},
                "計畫",
                "2024-01-01",
                "2024-12-31",
            ),
            # Neither disjoint year replaces the 2021 filter in force.
            (
                "2019、2021 年",
                {"2019": "include", "2021 年": "include"},
                None,
                "2021-01-01",
                "2021-12-31",
            ),
        )
        backend = self.use_conversation_engine()
        for query, roles, topic, start, end in cases:
            with self.subTest(query=query):
                previous = self.start_reference_session(backend, "CSV")
                backend.calls.clear()
                backend.plan = {
                    "kind": "new_search" if topic else "refine",
                    "topic": topic,
                    "roles": roles,
                }
                reply = self.reference_turn(query, 1)
                self.assertEqual("none", reply.reason)
                self.assertIsNotNone(reply.search)
                self.assertEqual(self.store.get(self.token).state, reply.state)
                self.assert_retrieval_dates(backend, start, end)
                if query == "2019、2021 年":
                    self.assertEqual(previous, reply.state)
                    self.assertTrue(reply.notices)

    def test_a_range_in_two_phrases_searches_both_ends(self):
        backend = self.use_conversation_engine()
        start, end = "2022 年 1 月 1 日", "2023 年 12 月 31 日"
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {start: "include", end: "include"},
        }
        reply = self.reference_turn(
            f"找 {start}起，至 {end}止的河川水質資料", 0
        )
        self.assertEqual(
            {"start": "2022-01-01", "end": "2023-12-31"},
            reply.state.time.model_dump(),
        )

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

    def test_origin_is_required_and_exact(self):
        for origin in (
            None,
            "null",
            "https://evil.test",
            ORIGIN + ".evil",
            ORIGIN + "/",
        ):
            headers = {"Origin": origin} if origin else {}
            self.assertEqual(
                self.client.post(
                    "/api/session", json={}, headers=headers
                ).status_code,
                403,
            )
        self.assertFalse(self.upstream.calls)

    def test_api_secrets_and_model_knobs_not_browser_inputs(self):
        for extra in (
            {"state": {}},
            {"context": {}},
            {"upstream": "http://evil"},
            {"model": "x"},
            {"top_k": 21},
            {"version": True},
            {"timezone": "bad/zone"},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(self.turn(**extra).status_code, 422)
        self.assertFalse(self.upstream.calls)

    def test_missing_expired_and_stale_tokens(self):
        response = self.client.post(
            "/api/turn",
            json={"query": "氣候", "version": 0},
            headers={"Origin": ORIGIN},
        )
        self.assertEqual(401, response.status_code)
        self.assertEqual("Bearer", response.headers["WWW-Authenticate"])
        self.assertEqual(self.turn(version=1).status_code, 409)
        self.store.delete(self.token)
        self.assertEqual(self.turn().status_code, 410)

    def test_reset_deletes_and_new_session_is_empty(self):
        self.turn()
        self.assertEqual(
            self.client.delete(
                "/api/session", headers=self.headers
            ).status_code,
            200,
        )
        new = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        self.assertEqual(self.store.get(new).state.topic, "")
        self.assertNotIn(self.token, self.store.items)

    def test_security_headers_and_no_store(self):
        headers = self.turn().headers
        self.assertIn("no-store", headers["cache-control"])
        self.assertIn(
            "frame-ancestors 'none'", headers["content-security-policy"]
        )
        self.assertIn("geolocation=()", headers["permissions-policy"])
        self.assertEqual("no-referrer", headers["referrer-policy"])
        self.assertNotIn("access-control-allow-origin", headers)

    def test_json_routes_keep_their_methods_and_ignore_browser_accept(self):
        response = self.client.get("/healthz", headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        for method, path, allowed in (
            ("HEAD", "/healthz", "GET"),
            ("OPTIONS", "/api/turn", "POST"),
            ("PUT", "/api/session", "GET, POST, PATCH, DELETE"),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.request(
                    method, path, headers=self.headers
                )
                self.assertEqual(response.status_code, 405)
                self.assertEqual(allowed, response.headers["Allow"])

    def test_non_post_bodies_are_rejected_before_views(self):
        for method, path in (
            ("GET", "/healthz"),
            ("GET", "/api/access"),
            ("HEAD", "/"),
            ("DELETE", "/api/session"),
        ):
            for length in ("0", "1"):
                with self.subTest(method=method, path=path, length=length):
                    response = self.client.request(
                        method,
                        path,
                        content=b"x",
                        headers={**self.headers, "Content-Length": length},
                    )
                    self.assertEqual(response.status_code, 400)
        self.assertFalse(self.upstream.calls)
        self.assertIn(self.token, self.store.items)
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(
            self.client.get("/api/access", headers=self.headers).status_code,
            200,
        )
        self.assertEqual(
            self.client.delete(
                "/api/session", headers=self.headers
            ).status_code,
            200,
        )

    def test_body_bounds_duplicate_keys_and_compression(self):
        raw = b"{}".ljust(4096)
        reply = self.client.post(
            "/api/session",
            content=raw,
            headers={**self.headers, "Content-Type": "application/json"},
        )
        self.assertEqual(200, reply.status_code)
        for raw, expected in (
            (b"a" * 4097, 413),
            (b'{"query":"a","query":"b"}', 400),
        ):
            response = self.client.post(
                "/api/turn",
                content=raw,
                headers={**self.headers, "Content-Type": "application/json"},
            )
            self.assertEqual(response.status_code, expected)
        response = self.client.post(
            "/api/session",
            json={},
            headers={**self.headers, "Content-Encoding": "gzip"},
        )
        self.assertEqual(response.status_code, 415)
        response = self.client.post(
            "/api/session",
            json={},
            headers={**self.headers, "Content-Length": "02"},
        )
        self.assertEqual(
            (411, {"error": {"code": "length_required"}}),
            (response.status_code, response.json()),
        )

    def test_ambiguous_headers_query_strings_and_length_mismatch_are_rejected(
        self,
    ):
        for name, value in (
            ("Origin", ORIGIN),
            ("Host", "testserver"),
            ("Authorization", "Bearer " + self.token),
            ("Content-Type", "application/json"),
            ("Content-Length", "2"),
        ):
            headers = [
                ("Origin", ORIGIN),
                (name, value),
                (name, value),
                ("Content-Type", "application/json"),
            ]
            with self.subTest(name=name):
                self.assertEqual(
                    self.client.post(
                        "/api/session", content=b"{}", headers=headers
                    ).status_code,
                    400,
                )
        self.assertEqual(
            self.client.post(
                "/api/session?extra=1", json={}, headers=self.headers
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/session",
                content=b"{}",
                headers={
                    **self.headers,
                    "Content-Type": "application/json",
                    "Content-Length": "1",
                },
            ).status_code,
            400,
        )
        self.assertFalse(self.upstream.calls)


class NativePublicBoundaryTests(unittest.TestCase):
    public_origin = "https://public.example.test"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        secret = Path(temporary.name) / "edge-key"
        secret.write_text("d" * 64)
        secret.chmod(0o600)
        settings = replace(
            SETTINGS,
            public_origin=self.public_origin,
            edge_secret_file=secret,
        )
        self.store, self.upstream = Sessions(), FakeUpstream()
        self.client = ASGITestClient(
            create_app(settings, self.upstream, self.store),
            raise_app_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.headers = {
            "Host": "public.example.test",
            "Origin": self.public_origin,
            "X-Depositar-Edge-Key": "d" * 64,
            "X-Depositar-Subject": "a" * 64,
            "X-Depositar-Principal-Kind": "guest",
            "X-Depositar-Access-Mode": "anonymous",
            "X-Depositar-Turn-Limit": "3",
            "X-Depositar-Window-Seconds": "60",
            "X-Depositar-Client-Network": "192.0.2.0/24",
        }

    def test_public_session_needs_the_edge_key_and_guest_owner(self):
        path = NATIVE_PUBLIC_PREFIX + "/api/session"
        for invalid in ("", "f" * 64):
            denied = self.client.post(
                path,
                headers={**self.headers, "X-Depositar-Edge-Key": invalid},
                json={},
            )
            self.assertEqual(401, denied.status_code)
            self.assertEqual("Depositar", denied.headers["WWW-Authenticate"])
        self.assertFalse(self.store.items)
        response = self.client.post(path, headers=self.headers, json={})
        self.assertEqual(200, response.status_code, response.text)
        session = response.json()
        self.assertNotIn("revision", session)
        token = session["token"]
        headers = {**self.headers, "Authorization": "Bearer " + token}
        foreign = {**headers, "X-Depositar-Subject": "b" * 64}
        self.assertEqual(
            410, self.client.get(path, headers=foreign).status_code
        )
        self.assertEqual(
            200, self.client.get(path, headers=headers).status_code
        )
        self.assertEqual(
            410,
            self.client.get(
                "/api/session", headers={**headers, "Origin": ORIGIN}
            ).status_code,
        )

    def test_https_origin_and_edge_network_are_used_for_turns(self):
        path = NATIVE_PUBLIC_PREFIX + "/api/session"
        response = self.client.post(
            path,
            headers={
                **self.headers,
                "Origin": self.public_origin.replace("https:", "http:"),
            },
            json={},
        )
        self.assertEqual(403, response.status_code)
        token = self.client.post(path, headers=self.headers, json={}).json()[
            "token"
        ]
        headers = {
            **self.headers,
            "Authorization": "Bearer " + token,
            "Forwarded": "for=203.0.113.10",
            "X-Real-IP": "203.0.113.10",
            "X-Forwarded-For": "203.0.113.10",
        }
        response = self.client.post(
            NATIVE_PUBLIC_PREFIX + "/api/turn",
            headers=headers,
            json={"query": "氣候", "version": 0},
        )
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()["result"]
        self.assertIsNone(result["search"])
        self.assertNotIn("revision", result)
        self.assertNotIn("X-BFF-Revision", response.headers)
        self.assertEqual(
            [self.store.network_key("192.0.2.0/24")], self.upstream.networks
        )
        self.assertEqual(
            "private",
            self.client.get("/api/access", headers={"Origin": ORIGIN}).json()[
                "mode"
            ],
        )

    def test_mixed_public_route_version_is_an_explicit_rejection(self):
        path = NATIVE_PUBLIC_PREFIX.replace("/v1", "/v2") + "/api/access"
        response = self.client.get(path, headers=self.headers)
        self.assertEqual(409, response.status_code)
        self.assertEqual(
            {"error": {"code": "public_entry_contract_changed"}},
            response.json(),
        )


class RawWebBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_origin_and_identity_reject_before_body_and_session_work(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            secret = Path(directory) / "edge-key"
            secret.write_text("1" * 64 + "\n")
            secret.chmod(0o600)
            store, upstream = Sessions(), FakeUpstream()
            app = create_app(
                replace(SETTINGS, edge_secret_file=secret), upstream, store
            )
            cases = (
                ([(b"origin", b"https://evil.example")], 403, 0),
                ([(b"origin", ORIGIN.encode())], 401, 1),
                ([(b"origin", ORIGIN.encode())] * 2, 400, 0),
            )
            for headers, status, authentication_calls in cases:
                sent = []

                async def unread():
                    self.fail("Body read before origin/identity rejection")

                async def send(message: dict[str, Any]):
                    sent.append(message)

                scope = {
                    "type": "http",
                    "method": "POST",
                    "path": "/api/session",
                    "headers": headers,
                    "query_string": b"",
                }
                with patch.object(
                    app.identity,
                    "authenticate",
                    wraps=app.identity.authenticate,
                ) as authenticate:
                    await app(scope, unread, send)
                self.assertEqual(sent[0]["status"], status)
                self.assertEqual(authenticate.call_count, authentication_calls)
            self.assertEqual(store.items, {})
            self.assertEqual(upstream.calls, [])

    async def test_replay_replaces_headers_and_reject_keeps_its_own_envelope(
        self,
    ):
        sent, received = [], []
        incoming = iter(
            [
                {"type": "http.request", "body": b"{}"},
                {"type": "http.disconnect"},
            ]
        )
        original = [
            (b"cache-control", b"public"),
            (b"x-content-type-options", b"fixture"),
            (b"fixture", b"retained"),
        ]

        async def receive():
            return next(incoming)

        async def send(message: dict[str, Any]):
            sent.append(message)

        async def downstream(
            scope: dict[str, Any],
            replay: Callable[[], Awaitable[dict[str, Any]]],
            send: Callable[[dict[str, Any]], Awaitable[None]],
        ):
            received.extend([await replay(), await replay()])
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": list(original),
                }
            )

        app = WebBoundary(
            downstream, SETTINGS, EdgeIdentity(), routes={"/healthz": "health"}
        )
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/healthz",
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", b"2"),
            ],
        }
        await app(scope, receive, send)
        self.assertEqual(
            received,
            [
                {"type": "http.request", "body": b"{}", "more_body": False},
                {"type": "http.disconnect"},
            ],
        )
        self.assertEqual(
            sent[0]["headers"][:3],
            [
                (b"fixture", b"retained"),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ],
        )
        sent.clear()
        scope["headers"] = [(b"content-type", b"text/plain")]

        async def unread():
            self.fail("Body read before media-type rejection")

        await app(scope, unread, send)
        self.assertEqual(sent[0]["status"], 415)
        self.assertNotIn(b"retry-after", dict(sent[0]["headers"]))
        self.assertNotIn(b"x-content-type-options", dict(sent[0]["headers"]))
        self.assertEqual(
            json.loads(sent[1]["body"]), {"error": {"code": "json_required"}}
        )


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


class WebAdmissionTests(unittest.IsolatedAsyncioTestCase):
    """The API's waiting line is the only queue; the website forwards to it."""

    async def asyncSetUp(self):
        self.store, self.upstream = Sessions(), FakeUpstream()
        self.client = self.website(
            create_app(SETTINGS, self.upstream, self.store)
        )

    def website(self, app: Application):
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )
        self.addAsyncCleanup(client.aclose)
        return client

    async def turn(
        self,
        token: str,
        version: int = 0,
        client: httpx.AsyncClient | None = None,
        **headers: Any,
    ):
        return await (client or self.client).post(
            "/api/turn",
            json={"query": "氣候", "version": version},
            headers={
                "Origin": ORIGIN,
                "Authorization": "Bearer " + token,
                **headers,
            },
        )

    async def test_extension_uses_the_session_boundary_and_server_clock(self):
        token = self.store.create()
        session = self.store.get(token)
        session.advance_turn()
        self.store.clock = lambda: session.expires - 1
        headers = {"Origin": ORIGIN, "Authorization": "Bearer " + token}
        for invalid, status in (
            ({}, 403),
            ({"Origin": ORIGIN}, 401),
            ({**headers, "Authorization": "Bearer " + "a" * 43}, 410),
        ):
            response = await self.client.patch(
                "/api/session", json={"extensions": 0}, headers=invalid
            )
            self.assertEqual(status, response.status_code)
        for body in (
            {"extensions": True},
            {"extensions": 5},
            {"extensions": 0, "capture": False},
        ):
            response = await self.client.patch(
                "/api/session", json=body, headers=headers
            )
            self.assertEqual(422, response.status_code)
        self.assertEqual(0, session.extensions)
        now = session.expires - 1
        self.store.clock = lambda: now
        response = await self.client.patch(
            "/api/session", json={"extensions": 0}, headers=headers
        )
        self.assertEqual(200, response.status_code)
        extension = response.json()["extension"]
        self.assertEqual(1, extension["extensions"])
        self.assertAlmostEqual(1801, extension["expires_in"])
        self.assertEqual([], self.upstream.calls)

    async def test_distress_reply_is_read_once_by_the_sending_attempt(self):
        self.upstream.status, self.upstream.reason = "rejected", "distress"
        self.upstream.log_without_question = True
        for prefix in ("", "v2:"):
            with self.subTest(prefix=prefix):
                token = self.store.create()
                attempt = "0:" + "a" * 32
                reply = await self.turn(
                    token, **{"X-Search-Turn": prefix + attempt}
                )
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertTrue(reply.json()["result"]["search_anyway"])
                session = self.store.get(token)
                self.assertEqual(0, session.version)
                self.assertEqual((), session.history)
                self.assertNotIn("氣候", repr(session))
                self.assertIsNone(session.saved_reply)
                headers = {
                    "Origin": ORIGIN,
                    "Authorization": "Bearer " + token,
                }
                for lookup, expected in (
                    ("0:" + "b" * 32, 204),
                    (attempt, 200),
                    (attempt, 204),
                ):
                    recovered = await self.client.get(
                        "/api/session",
                        headers={**headers, "X-Search-Turn": lookup},
                    )
                    self.assertEqual(expected, recovered.status_code)
                    if expected == 200:
                        self.assertEqual(reply.json(), recovered.json())
                        self.assertNotIn("interaction", recovered.json())
                self.assertFalse(session.admitted_attempts)

    async def test_help_expires_without_retiring_the_previous_reply(self):
        now = 0
        self.store.clock = lambda: now
        token = self.store.create()
        prior = "a" * 32
        await self.turn(token, **{"X-Search-Turn": "0:" + prior})
        self.upstream.status, self.upstream.reason = "rejected", "distress"
        now = 1
        attempt = "b" * 32
        await self.turn(token, 1, **{"X-Search-Turn": "1:" + attempt})
        _, status, saved = await self.store.reconcile(token, None, 0, [prior])
        self.assertEqual("committed", status)
        self.assertIsNotNone(saved)
        now = self.store.get(token).help_expires
        _, status, saved = await self.store.reconcile(
            token, None, 1, [attempt]
        )
        self.assertEqual("not_admitted", status)
        self.assertIsNone(saved)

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
                "depositarai.api.conversation.execute.periods.sealed_bundle",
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

    async def test_count_recovery_checks_both_sides_of_the_turn(self):
        initial = ("b" * 64, "c" * 64)
        changed = (initial[0], "d" * 64)
        result = TurnResponse(
            status="ok",
            reason="catalog_count",
            message="1 dataset matches: format CSV.",
            state=SearchState(),
            revision="b" * 40,
        )
        for after in (initial, changed, None):
            token = self.store.create()
            attempt = {"X-Search-Turn": "0:" + "a" * 32}
            snapshots = iter([initial, after, initial])

            async def snapshot():
                return next(snapshots)

            self.upstream.catalog_snapshot = snapshot
            with patch.object(self.upstream, "turn", return_value=result):
                saved = await self.turn(token, **attempt)
            self.assertEqual(200, saved.status_code, saved.text)
            recovered = await self.client.get(
                "/api/session",
                headers={
                    "Origin": ORIGIN,
                    "Authorization": "Bearer " + token,
                    **attempt,
                },
            )
            self.assertEqual(
                saved.json()
                if after == initial
                else {"status": "committed", "version": 1},
                recovered.json(),
            )

    async def test_admission_key_is_derived_by_the_website_per_session(self):
        first, second = self.store.create(), self.store.create()
        forged = {
            "X-Depositar-Client": "f" * 64,
            "X-Depositar-Session": "f" * 64,
        }
        self.assertEqual(200, (await self.turn(first, **forged)).status_code)
        self.assertEqual(200, (await self.turn(second)).status_code)
        self.assertEqual(200, (await self.turn(first, 1)).status_code)
        keys = self.upstream.clients
        self.assertEqual(keys[0], self.store.client_key(self.store.get(first)))
        self.assertEqual(keys[0], keys[2])
        self.assertNotEqual(keys[0], keys[1])
        cache_keys = self.upstream.session_keys
        self.assertEqual(cache_keys[0], cache_keys[2])
        self.assertNotEqual(cache_keys[0], cache_keys[1])
        self.assertNotEqual(cache_keys[0], keys[0])
        for key in keys + cache_keys:
            self.assertRegex(key, "^[0-9a-f]{64}$")
            self.assertNotIn(key, {"f" * 64, first, second})

    async def test_reset_revokes_the_session_without_an_api_notification(self):
        token = self.store.create()
        self.assertEqual(200, (await self.turn(token)).status_code)

        response = await self.client.delete(
            "/api/session",
            headers={"Origin": ORIGIN, "Authorization": "Bearer " + token},
        )
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(410, (await self.turn(token)).status_code)
        self.assertEqual(1, len(self.upstream.calls))

    async def test_reset_changes_cache_generation_for_both_apis(self):
        fixture = GenerationCacheFixture(self, self.store, self.store)
        await fixture.check_reset()

    async def test_late_cache_write_stays_in_the_retired_generation(self):
        fixture = GenerationCacheFixture(self, self.store, self.store)
        await fixture.check_late_write()

    async def test_mixed_topics_under_concurrent_admission(self):
        topics = ("coral reef", "forest canopy", "river quality") * 2
        identities = [f"{number:032x}" for number in range(len(topics))]
        sessions = [
            await open_session(self.store, identity) for identity in identities
        ]
        api = cache_api()
        # The overflow runs scope too, but never reaches the planner.
        api.backend.pause_on = "conversation_plan"
        queued = []
        degraded = 0
        for burst in range(4):
            if burst in (1, 2):
                token, _ = sessions[burst]
                await self.store.clear(token, None, bool)
                sessions[burst] = await open_session(
                    self.store, identities[burst]
                )
            replies = await self.cache_burst(api, sessions, topics)
            degraded += sum(reply.status == "degraded" for reply in replies)
            self.assertEqual(
                ["ok"] * 5 + ["degraded"], [reply.status for reply in replies]
            )
            queued.extend(reply.timing_ms["queue"] for reply in replies[1:5])
        translations = api.backend.count("conversation_translate")
        print(
            f"CPU cache fixture: turns=24 translations={translations} "
            f"queued={len(queued)} queue_median_ms={median(queued):.2f} "
            f"queue_max_ms={max(queued):.2f} degraded={degraded}/24"
        )
        self.assertEqual(7, translations)
        self.assertEqual(4, degraded)
        self.assertGreaterEqual(min(queued), 10)
        self.assertEqual(0, api.slots.used)

    async def cache_burst(
        self,
        api: ConversationEngine,
        sessions: Sequence[tuple[str, ScoreCacheSessionKey]],
        topics: Sequence[str],
    ):
        api.backend.entered.clear()
        api.backend.release.clear()
        queued = asyncio.Event()
        loop = asyncio.get_running_loop()
        admissions = 0

        def observe(event):
            nonlocal admissions
            if event == "queue":
                admissions += 1
                if admissions == 4:
                    # Measure ten milliseconds from the last admission.
                    loop.call_later(0.01, queued.set)

        with patch.object(api.slots, "observe", observe):
            turns = [
                asyncio.create_task(cache_turn(api, scope, topic))
                for (_, scope), topic in zip(sessions, topics, strict=True)
            ]
            try:
                async with asyncio.timeout(5):
                    await api.backend.entered.wait()
                    await queued.wait()
                    overflow = await turns[-1]
                    self.assertEqual(overflow.status, "degraded")
                    self.assertEqual(admissions, 4)
            finally:
                api.backend.release.set()
                replies = await asyncio.wait_for(asyncio.gather(*turns), 5)
        return replies

    def test_public_owner_sessions_share_one_key_per_process(self):
        alice, bob = "user:" + "a" * 64, "guest:" + "a" * 64

        def create(store: Sessions, owner: str):
            return store.get(store.create(owner), owner)

        session_a = create(self.store, alice)
        session_b = create(self.store, alice)
        first = self.store.client_key(session_a)
        self.assertEqual(first, self.store.client_key(session_b))
        self.assertNotEqual(
            first, self.store.client_key(create(self.store, bob))
        )
        self.assertNotIn("a" * 64, first)
        # Another process (a restart) derives unrelated keys.
        other = Sessions()
        self.assertNotEqual(first, other.client_key(create(other, alice)))
        self.assertNotEqual(
            self.store.cache_key(session_a), self.store.cache_key(session_b)
        )

    async def test_charged_busy_reaches_the_browser(self):
        token = self.store.create()
        attempt = "0:" + "a" * 32
        headers = {"X-Search-Turn": "v2:" + attempt}
        self.upstream.error = UpstreamError(429, 7, charged=True)
        response = await self.turn(token, **headers)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["x-depositar-turn-charged"], "1")
        self.assertNotIn("x-depositar-quota-refund", response.headers)

        lookup = await self.client.get(
            "/api/session",
            headers={
                "Authorization": "Bearer " + token,
                "X-Search-Turn": attempt,
            },
        )
        self.assertEqual(lookup.status_code, 200)
        self.assertEqual(lookup.json()["status"], "failed")
        self.upstream.error = None
        duplicate = await self.turn(token, **headers)
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json()["error"]["code"], "attempt_failed")
        self.assertEqual(len(self.upstream.calls), 1)

    async def test_api_busy_reaches_the_browser_with_its_hint(self):
        token = self.store.create()
        self.upstream.error = UpstreamError(429, 7)
        # Without a public entrance no quota exists to return.
        response = await self.turn(
            token, **{"X-Depositar-Quota-Nonce": "0" * 32}
        )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], "busy")
        self.assertEqual(response.headers["retry-after"], "7")
        self.assertNotIn("x-depositar-turn-charged", response.headers)
        self.assertNotIn("x-depositar-quota-refund", response.headers)
        session = self.store.get(token)
        self.assertEqual(
            (0, False, ""),
            (session.version, session.busy, session.state.topic),
        )
        self.upstream.error = None
        retry = await self.turn(token)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(1, self.store.get(token).version)

    async def test_upstream_busy_does_not_exhaust_turn_attempts(self):
        token = self.store.create()
        self.upstream.error = UpstreamError(429, 1)
        for index in range(64):
            response = await self.turn(
                token, **{"X-Search-Turn": f"v2:0:{index:032x}"}
            )
            self.assertEqual(response.status_code, 429, response.text)
            self.assertEqual(response.json()["error"]["code"], "busy")

        self.upstream.error = None
        response = await self.turn(
            token, **{"X-Search-Turn": f"v2:0:{64:032x}"}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["version"], 1)

    async def test_upstream_busy_retracts_only_its_own_attempt(self):
        token = self.store.create()
        failed, refused = "a" * 32, "b" * 32
        self.upstream.error = UpstreamError(503)
        response = await self.turn(
            token, **{"X-Search-Turn": f"v2:0:{failed}"}
        )
        self.assertEqual(response.status_code, 503, response.text)

        self.upstream.error = UpstreamError(429, 1)
        response = await self.turn(
            token, **{"X-Search-Turn": f"v2:0:{refused}"}
        )
        self.assertEqual(response.status_code, 429, response.text)
        self.assertEqual(self.store.get(token).admitted_attempts, {failed})

        self.upstream.error = None
        response = await self.turn(
            token, **{"X-Search-Turn": f"v2:0:{refused}"}
        )
        self.assertEqual(response.status_code, 200, response.text)

    async def test_full_attempt_history_allows_a_single_manual_submission(
        self,
    ):
        token = self.store.create()
        self.upstream.error = UpstreamError(503)
        for index in range(64):
            response = await self.turn(
                token, **{"X-Search-Turn": f"v2:0:{index:032x}"}
            )
            self.assertEqual(response.status_code, 503, response.text)
            self.assertEqual(
                response.json()["error"]["code"], "upstream_unavailable"
            )

        self.upstream.error = None
        fresh = f"0:{64:032x}"
        response = await self.turn(token, **{"X-Search-Turn": f"v2:{fresh}"})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["error"]["code"], "attempt_capacity")
        for prefix in ("v2:", ""):
            response = await self.turn(
                token, **{"X-Search-Turn": f"{prefix}0:{0:032x}"}
            )
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(
                response.json()["error"]["code"], "attempt_failed"
            )
        self.assertEqual(len(self.store.get(token).admitted_attempts), 64)

        saved = await self.turn(token, **{"X-Search-Turn": fresh})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["version"], 1)
        next_turn = await self.turn(
            token, version=1, **{"X-Search-Turn": "v2:1:" + "a" * 32}
        )
        self.assertEqual(next_turn.status_code, 200, next_turn.text)
        stale = await self.turn(token, **{"X-Search-Turn": fresh})
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(stale.json()["error"]["code"], "session_changed")

    async def test_batch_lookup_requires_same_version_and_an_exact_match(self):
        token = self.store.create()
        winner = "b" * 32
        candidates = [f"0:{c * 32}" for c in "abcd"]
        saved = await self.turn(token, **{"X-Search-Turn": f"0:{winner}"})
        self.assertEqual(saved.status_code, 200, saved.text)

        async def lookup(ids: Sequence[str]):
            return await self.client.get(
                "/api/session",
                headers={
                    "Authorization": "Bearer " + token,
                    "X-Search-Turn": ",".join(ids),
                },
            )

        recovered = await lookup(candidates)
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json(), saved.json())
        self.assertEqual((await lookup(candidates[2:])).status_code, 409)
        for invalid in (
            [""],
            [*candidates, "0:" + "e" * 32],
            [candidates[0], "1:" + winner],
            [candidates[0], "v2:0:" + winner],
            ["v2:" + candidates[0], candidates[1]],
            [candidates[0], ""],
        ):
            response = await lookup(invalid)
            self.assertEqual(response.status_code, 422, response.text)
        response = await self.turn(
            token, **{"X-Search-Turn": ",".join(candidates)}
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(len(self.upstream.calls), 1)

    async def test_a_previous_version_attempt_cannot_label_a_new_turn(self):
        token = self.store.create()
        self.assertEqual(200, (await self.turn(token)).status_code)
        stale = await self.turn(
            token, version=1, **{"X-Search-Turn": "0:" + "a" * 32}
        )
        self.assertEqual(422, stale.status_code)
        self.assertEqual(len(self.upstream.calls), 1)

    async def test_private_reset_revokes_a_running_search(self):
        token = self.store.create()
        started = self.store.begin(token, 0)
        self.assertTrue(started.busy)
        reply = await self.client.delete(
            "/api/session",
            headers={"Origin": ORIGIN, "Authorization": "Bearer " + token},
        )
        self.assertEqual(200, reply.status_code)
        self.assertNotIn(token, self.store.items)

    async def test_invalid_edit_from_api_is_not_committed_as_a_reply(self):
        token = self.store.create()
        first = await self.turn(token)
        key = first.json()["condition_editor"]["ids"]["formats_include"]
        self.upstream.error = UpstreamError(422)
        rejected = await self.client.post(
            "/api/turn",
            json={"version": 1, "edit": {"op": "remove", "id": key}},
            headers={"Origin": ORIGIN, "Authorization": "Bearer " + token},
        )
        self.assertEqual(422, rejected.status_code)
        self.assertEqual(
            rejected.json()["error"]["code"], "invalid_condition_edit"
        )
        self.assertEqual(self.store.get(token).version, 1)

    async def test_batch_lookup_uses_primary_attempt_for_uncommitted_turn(
        self,
    ):
        token = self.store.create()
        failed, absent = f"0:{'a' * 32}", f"0:{'b' * 32}"
        self.upstream.error = UpstreamError(503)
        rejected = await self.turn(token, **{"X-Search-Turn": f"v2:{failed}"})
        self.assertEqual(rejected.status_code, 503, rejected.text)

        for first, second, expected in (
            (failed, absent, 200),
            (absent, failed, 204),
        ):
            response = await self.client.get(
                "/api/session",
                headers={
                    "Authorization": "Bearer " + token,
                    "X-Search-Turn": f"{first},{second}",
                },
            )
            self.assertEqual(response.status_code, expected, response.text)
            if expected == 200:
                self.assertEqual(response.json()["status"], "failed")
            else:
                self.assertEqual(
                    response.headers["X-Search-Turn-Status"], "not_admitted"
                )
        self.assertEqual(self.store.get(token).admitted_attempts, {failed[2:]})

    async def test_open_request_cap_rejects_before_any_session_work(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original_turn = self.upstream.turn

        async def blocked_turn(
            payload: dict[str, Any],
            client: str | None = None,
            network: str | None = None,
            session: ScoreCacheSessionKey | None = None,
        ):
            entered.set()
            await release.wait()
            return await original_turn(payload, client, network, session)

        self.upstream.turn = blocked_turn
        with patch("depositarai.website_backend.app.UPSTREAM_TURNS", 1):
            client = self.website(
                create_app(SETTINGS, self.upstream, self.store)
            )
        first, second = self.store.create(), self.store.create()
        task = asyncio.create_task(self.turn(first, client=client))
        await asyncio.wait_for(entered.wait(), 2)
        response = await self.turn(second, client=client)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], "busy")
        self.assertEqual(response.headers["retry-after"], "2")
        self.assertFalse(self.store.get(second).busy)
        release.set()
        self.assertEqual((await asyncio.wait_for(task, 2)).status_code, 200)
        self.assertEqual(1, len(self.upstream.calls))

    async def upstream_turn(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        client: str,
        network: str | None = None,
        session: ScoreCacheSessionKey | None = None,
    ):
        factory = httpx.AsyncClient
        with (
            patch(
                "depositarai.website_backend.upstream.read_secret",
                return_value="1" * 64,
            ),
            patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=httpx.MockTransport(handler), **kwargs
                ),
            ),
        ):
            return await Upstream(SETTINGS).turn(
                {"query": "氣候"}, client, network, session
            )

    async def test_upstream_sends_the_key_and_keeps_a_bounded_hint(self):
        for value, expected in (
            ("7", 7),
            ("99", 99),
            (None, 2),
            ("0", 2),
            ("100", 2),
            ("1.5", 2),
            ("Wed, 21 Oct 2030 07:28:00 GMT", 2),
        ):
            seen = []

            def handler(request: httpx.Request):
                seen.append(request.headers.get("x-depositar-client"))
                headers = {} if value is None else {"Retry-After": value}
                return httpx.Response(429, headers=headers)

            with (
                self.subTest(value=value),
                self.assertRaises(UpstreamError) as caught,
            ):
                await self.upstream_turn(handler, "c" * 64)
            self.assertEqual(429, caught.exception.status)
            self.assertEqual(expected, caught.exception.retry_after)
            self.assertEqual(["c" * 64], seen)
        seen = []

        def unkeyed(request: httpx.Request):
            seen.append(request.headers.get("x-depositar-client"))
            return httpx.Response(429)

        with self.assertRaises(UpstreamError):
            await self.upstream_turn(unkeyed, None)
        self.assertEqual([None], seen)

    async def test_upstream_sends_the_network_key_beside_the_client_key(self):
        seen = []
        session = ScoreCacheSessionKey(
            "e" * 64, int(time.time() * 1000) + 60_000
        )

        def handler(request: httpx.Request):
            seen.append(
                (
                    request.headers.get("x-depositar-client"),
                    request.headers.get("x-depositar-client-network"),
                    request.headers.get("x-depositar-session"),
                    request.headers.get("x-depositar-session-expiry"),
                    request.headers["authorization"],
                )
            )
            return httpx.Response(429)

        for network in ("d" * 64, None):
            with self.assertRaises(UpstreamError):
                await self.upstream_turn(handler, "c" * 64, network, session)
        self.assertEqual(
            [
                (
                    "c" * 64,
                    network,
                    session.key,
                    str(session.expires_at_ms),
                    "Bearer " + "1" * 64,
                )
                for network in ("d" * 64, None)
            ],
            seen,
        )


def test_only_temporary_problems_have_a_retry_hint():
    assert problem(429, "session_capacity").headers["Retry-After"] == "2"
    assert problem(503, "unavailable").headers["Retry-After"] == "2"
    assert "Retry-After" not in problem(400, "invalid_request").headers
    assert "Retry-After" not in problem(409, "session_changed").headers
    assert "Retry-After" not in problem(410, "session_expired").headers


class WebBodyDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_body_cancels_receive_with_website_error(
        self,
    ):
        store, upstream = Sessions(), FakeUpstream()
        token = store.create()
        app = create_app(SETTINGS, upstream, store)
        original_wait = asyncio.wait_for

        async def shortened_wait(awaitable: Awaitable[Any], timeout: float):
            self.assertEqual(timeout, 5)
            return await original_wait(awaitable, timeout=0.01)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            for method, path in (
                ("GET", "/healthz"),
                ("HEAD", "/"),
                ("DELETE", "/api/session"),
                ("POST", "/api/session"),
                ("POST", "/api/turn"),
            ):
                with self.subTest(method=method, path=path):
                    entered, cancelled = asyncio.Event(), asyncio.Event()

                    async def stalled_body():
                        entered.set()
                        try:
                            await asyncio.Event().wait()
                        finally:
                            cancelled.set()
                        yield b""

                    headers = {
                        "Origin": ORIGIN,
                        "Authorization": "Bearer " + token,
                        "Content-Length": "2" if method == "POST" else "0",
                        "Content-Type": "application/json",
                    }
                    with patch(
                        "depositarai.http_server.body.asyncio.wait_for",
                        side_effect=shortened_wait,
                    ):
                        response = await client.request(
                            method,
                            path,
                            content=stalled_body(),
                            headers=headers,
                        )
                    self.assertEqual(response.status_code, 408)
                    self.assertNotIn("Retry-After", response.headers)
                    if method != "HEAD":
                        self.assertEqual(
                            response.json()["error"]["code"], "request_timeout"
                        )
                    self.assertTrue(entered.is_set())
                    self.assertTrue(cancelled.is_set())
        self.assertEqual(len(store.items), 1)
        self.assertFalse(store.get(token).busy)
        self.assertFalse(upstream.calls)


class WebsiteRouteTests(unittest.TestCase):
    def setUp(self):
        self.store = Sessions()
        self.client = ASGITestClient(
            create_app(SETTINGS, FakeUpstream(), self.store)
        )
        self.addCleanup(self.client.close)

    def test_website_does_not_serve_frontend_files_or_fallback_pages(self):
        for path in ("/", "/index.html", "/assets/site.css", "/missing"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)

    def test_api_routes_are_exact_and_missing_routes_do_not_create_sessions(
        self,
    ):
        for path in ("/api/access/", "/api/missing", "/api/assets/site.css"):
            with self.subTest(path=path):
                response = self.client.get(path, headers={"Origin": ORIGIN})
                self.assertEqual(response.status_code, 404)
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})
        self.assertEqual(
            self.client.get("/api/access").json(),
            {
                "mode": "private",
                "principal": {"kind": "private", "id": None},
                "access_verified": True,
                "can_search": True,
                "limits": {"turns": None, "window_seconds": None},
                "trace_policy": {
                    "available": False,
                    "consent_version": "search-trace-v2",
                    "notice_version": "search-trace-v2",
                    "retention_days": 7.0,
                },
            },
        )

    def test_access_reloads_kubelet_projected_notice(self):
        projected = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = projected / site_notice.FILENAME
        data = projected / "..data"
        key.symlink_to(Path(data.name) / key.name)
        settings = replace(SETTINGS, projected_notice_root=projected)
        client = ASGITestClient(create_app(settings, FakeUpstream()))
        self.addCleanup(client.close)
        headers = {"X-Depositar-Access-Version": "3"}
        baseline = self.client.get("/api/access", headers=headers).json()

        def access():
            response = client.get("/api/access", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["cache-control"])
            value = response.json()
            shown = value.pop("site_notice", None)
            self.assertEqual(baseline, value)
            return shown

        def project(generation: str, payload: bytes):
            directory = projected / generation
            directory.mkdir()
            (directory / key.name).write_bytes(payload)
            link = projected / "..data_tmp"
            link.symlink_to(generation, target_is_directory=True)
            link.replace(data)

        clock = self.enterContext(
            patch.object(site_notice, "datetime", wraps=datetime)
        )
        clock.now.return_value = datetime(2030, 1, 15, 12, tzinfo=timezone.utc)
        notice = {
            "start": "2030-01-15T13:00:00Z",
            "end": "2030-01-15T14:00:00Z",
            "kind": "scheduled",
            "text": "預定維護。",
        }
        self.assertIsNone(access())
        project("..one", json.dumps(notice).encode())
        self.assertEqual(notice, access())
        replacement = notice | {"kind": "degraded", "text": "搜尋較慢。"}
        project("..two", json.dumps(replacement).encode())
        self.assertEqual(replacement, access())
        project(
            "..empty", json.dumps(notice | {"end": notice["start"]}).encode()
        )
        self.assertIsNone(access())
        clock.now.return_value = datetime(2030, 1, 15, 14, tzinfo=timezone.utc)
        self.assertIsNone(access())
        clock.now.return_value = datetime(2030, 1, 15, 12, tzinfo=timezone.utc)
        full = json.dumps(notice).encode().ljust(site_notice.MAX_BYTES)
        project("..full", full)
        self.assertEqual(notice, access())
        project("..three", full + b"x")
        self.assertIsNone(access())
        project(
            "..four", json.dumps(notice | {"text": "<b>維護</b>"}).encode()
        )
        self.assertIsNone(access())
        project("..broken", b"{")
        self.assertIsNone(access())
        project("..five", json.dumps(notice).encode())
        self.assertEqual(notice, access())
        key.unlink()
        self.assertIsNone(access())

    def test_shutdown_clears_ram_sessions(self):
        self.store.create()
        self.assertTrue(self.store.items)
        self.client.close()
        self.assertEqual(self.store.items, {})


class WebsiteFixtureTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixture_planner_names_the_subject_of_a_first_message(self):
        from tests.support.web_fixture import Backend

        backend = Backend()
        for query, topic, expected in (
            ("找 2025 年的氣候資料", "", "氣候"),
            ("農曆新年資料集", "", "農曆新年"),
            ("澎湖的古蹟", "", "澎湖古蹟"),
            ("找 2018 年的潮位觀測", "", "潮位觀測"),
            ("雪" * 512, "", "雪" * 256),
            ("x" * 512, "", "x" * 256),
            ("只要 CSV", "氣候", None),
        ):
            with self.subTest(query=query, topic=topic):
                state = SearchState(topic=topic)
                mentions = read_mentions(query)
                request = planner_request(query, state, mentions, {})
                raw = await backend.call(
                    "conversation_plan", request.model_dump(), 1
                )
                reply = read_reply(raw["reply"], query, state, mentions, {})
                self.assertEqual(expected, reply.topic)
                self.assertEqual(
                    "refine" if topic else "new_search", reply.kind
                )
        self.assertEqual(
            await backend.call(
                "scope", {"query": "Python", "literal_query": "Python"}, 1
            ),
            {"decision": "out_of_scope"},
        )
        self.assertEqual(
            await backend.call(
                "scope", {"query": "氣候", "literal_query": "氣候"}, 1
            ),
            {"decision": "search"},
        )
        self.assertEqual(
            await backend.call("ready", {}, 1),
            {"ready": True, "documents": 5, "reranker_ready": True},
        )
        self.assertEqual(backend.calls, [("ready", {}, 1)])


class FixtureImportTests(unittest.TestCase):
    def test_http_fixture_imports_do_not_load_test_suites_or_test_clients(
        self,
    ):
        from tests.support import web_support

        self.assertIs(FakeUpstream, web_support.FakeUpstream)
        self.assertIs(SETTINGS, web_support.SETTINGS)
        self.assertEqual(ORIGIN, web_support.ORIGIN)
        root = repository_root()
        probe = root / "tests/support/fixture_data/import_web_fixtures.py"
        completed = subprocess.run(
            [sys.executable, "-I", "-B", str(probe), str(root)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            "HTTP fixtures import independently\n", completed.stdout
        )


class TransportTests(unittest.TestCase):
    def test_count_recovery_requires_the_original_catalog_and_withdrawals(
        self,
    ):
        current = ["b" * 64, "c" * 64]

        def handle(request: httpx.Request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/v1/version")
            return httpx.Response(
                200,
                json={
                    "catalog_manifest_sha256": current[0],
                    "eligibility": {"sha256": current[1]},
                },
            )

        upstream = Upstream(SETTINGS)
        saved = SavedReply(
            revision="b" * 40,
            result={"catalog_count": True},
            context_used={},
        )
        factory = httpx.AsyncClient
        with (
            patch(
                "depositarai.website_backend.upstream.read_secret",
                return_value="1" * 64,
            ),
            patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=httpx.MockTransport(handle), **kwargs
                ),
            ),
        ):
            self.assertFalse(asyncio.run(_can_replay(saved, upstream)))
            saved.count_snapshot = tuple(current)
            self.assertTrue(asyncio.run(_can_replay(saved, upstream)))
            for index in (0, 1):
                original = current[index]
                current[index] = "d" * 64
                self.assertFalse(asyncio.run(_can_replay(saved, upstream)))
                current[index] = original

    def search_response(self):
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            ConversationFixture(),
        )
        response = asyncio.run(
            engine.turn(TurnRequest(query="氣候"), "website-transport-test")
        )
        self.assertEqual(response.status, "ok")
        self.assertTrue(response.search.cards)
        return response.model_dump()

    def invoke(
        self, handler: Callable[[httpx.Request], httpx.Response], payload=None
    ):
        factory = httpx.AsyncClient
        with (
            patch(
                "depositarai.website_backend.upstream.read_secret",
                return_value="1" * 64,
            ),
            patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=httpx.MockTransport(handler), **kwargs
                ),
            ) as constructor,
        ):
            value = asyncio.run(
                Upstream(SETTINGS).turn(payload or {"query": "氣候"})
            )
            self.assertFalse(constructor.call_args.kwargs["trust_env"])
            self.assertFalse(constructor.call_args.kwargs["follow_redirects"])
            context = constructor.call_args.kwargs["verify"]
            self.assertIsInstance(context, ssl.SSLContext)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertEqual(
                context.get_ca_certs(binary_form=True),
                httpx.create_ssl_context(trust_env=False).get_ca_certs(
                    binary_form=True
                ),
            )
            return value

    def test_fixed_endpoint_credential_and_schema(self):
        def handler(request: httpx.Request):
            self.assertEqual(
                str(request.url), "http://conversation-api:8000/v1/turn"
            )
            self.assertEqual(
                request.headers["authorization"], "Bearer " + "1" * 64
            )
            return httpx.Response(
                200,
                json=TurnResponse(
                    status="rejected",
                    message="不支援",
                    state=SearchState(),
                    revision="a" * 40,
                ).model_dump(),
            )

        self.assertEqual(self.invoke(handler).status, "rejected")

    def test_neighbouring_servers_preserve_log_suppression(self):
        old = {
            "status": "degraded",
            "message": "Example",
            "state": {},
            "revision": "a" * 40,
            "private": True,
            "search": {
                **plain_search().model_dump(),
                "api_version": "1-draft",
            },
        }

        def old_api(request: httpx.Request):
            self.assertIn(TURN_CONTRACT_HEADER, request.headers)
            return httpx.Response(200, json=old)

        result = self.invoke(old_api)
        self.assertTrue(result.log_without_question)
        self.assertIs(result.model_dump()["log_without_question"], True)
        self.assertEqual(result.search.api_version, "1")
        self.assertNotIn("private", result.model_dump())
        for flag in (True, False):
            with self.assertRaises(ValueError):
                TurnResponse.model_validate(
                    {**old, "log_without_question": flag}
                )

        headers = {"X-Depositar-Overview-Publishers": "1"}
        reply = _turn_response_data(result, result.model_dump(), headers)
        self.assertTrue(reply["private"])
        self.assertNotIn("log_without_question", reply)
        self.assertEqual(reply["search"]["api_version"], "1-draft")
        headers[TURN_CONTRACT_HEADER] = "34"
        self.assertEqual(
            _turn_response_data(result, result.model_dump(), headers),
            result.model_dump(),
        )

    def test_current_search_response_passes_the_website_boundary(self):
        value = self.search_response()
        self.assertTrue(
            {"answer", "planning_status", "clarification"}.isdisjoint(
                value["search"]
            )
        )
        result = self.invoke(lambda _request: httpx.Response(200, json=value))
        self.assertEqual(result.model_dump(), value)

    def test_unapplied_wording_notices_reach_the_browser_reply(self):
        backend = ConversationFixture()
        backend.plan = {
            **PLAN,
            "topic": "河川",
            "roles": {"台北市": "exclude", "英文資料": "include"},
        }
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )
        produced = asyncio.run(
            engine.turn(
                TurnRequest(
                    query="請直接告訴我除了台北市以外的河川英文資料哪個比較好？"
                    "最好有測站資料"
                ),
                "website-notice-test",
            )
        )
        result = self.invoke(
            lambda _request: httpx.Response(200, json=produced.model_dump())
        )
        browser = BrowserTurnResponse.model_validate(
            result.model_dump(exclude=TRACE_ONLY)
        )
        self.assertEqual(
            [
                "未套用的條件：排除 台北市。"
                + MESSAGES["place_exclusion_unapplied"],
                "未套用的條件：偏好測站資料。"
                + MESSAGES["preference_unapplied"],
                MESSAGES["value_not_answered"],
            ],
            browser.notices,
        )
        self.assertEqual("河川", browser.state.topic)

    def test_dataset_coverage_passes_through_without_inferred_dates(self):
        for coverage in (
            {"start": "2020", "end": "2025", "status": "complete"},
            {"start": "2024-03", "end": "2024-03", "status": "complete"},
            {"start": "2020", "end": None, "status": "partial"},
            {"start": None, "end": "2025", "status": "partial"},
            {"start": None, "end": None, "status": "absent"},
            {"start": "not a date", "end": None, "status": "invalid"},
        ):
            coverage = {**coverage, "source": "metadata"}
            with self.subTest(coverage=coverage):
                value = self.search_response()
                value["state"]["time"] = {"start": "2024", "end": "2024"}
                value["search"]["cards"][0].update(
                    temporal_coverage=coverage, metadata_modified="2020-01-01"
                )
                result = self.invoke(
                    lambda _request: httpx.Response(200, json=value)
                )
                self.assertEqual(
                    result.model_dump()["search"]["cards"][0][
                        "temporal_coverage"
                    ],
                    coverage,
                )

    def test_title_coverage_passes_through_with_its_source(self):
        coverage = {
            "start": "2025-05",
            "end": "2025-05",
            "status": "complete",
            "source": "title",
        }
        value = self.search_response()
        value["search"]["cards"][0]["temporal_coverage"] = coverage
        result = self.invoke(lambda _request: httpx.Response(200, json=value))
        self.assertEqual(
            result.model_dump()["search"]["cards"][0]["temporal_coverage"],
            coverage,
        )

    def test_card_language_fields_pass_through_upstream(self):
        for language_fields in (
            {"language": ["zho"]},
            {"inferred_language": "zho"},
            {"language": ["eng", "nld"]},
            {},
        ):
            with self.subTest(language_fields=language_fields):
                value = self.search_response()
                value["search"]["cards"][0].update(language_fields)
                result = self.invoke(
                    lambda _request: httpx.Response(200, json=value)
                )
                self.assertEqual(value, result.model_dump())

    def test_chinese_turn_at_the_limit_and_one_byte_over(self):
        value = TurnResponse(
            status="degraded",
            message="氣候資料",
            state=SearchState(),
            search=plain_search(),
            revision="b" * 40,
        ).model_dump()
        card = {**_card(result(1, 1.0), 1), "condition_status": "not_checked"}
        value["search"].update(cards=[card], candidate_count=1)
        plain = compact_json(value)
        card["language"] = ["繁體中文"]
        card["presentation"] = {"missing_links": ["氣候觀測資料"]}
        raw = compact_json(value)
        limit = MAX_TURN_RESPONSE_BYTES + len(raw) - len(plain)
        self.assertEqual(turn_response_budget(value), limit)
        # JSON whitespace counts on the wire, even after validation.
        body = raw.ljust(limit)
        accepted = self.invoke(
            lambda _request: httpx.Response(200, content=body)
        )
        self.assertEqual(accepted, TurnResponse.model_validate(value))
        with self.assertRaises(UpstreamError) as caught:
            self.invoke(
                lambda _request: httpx.Response(200, content=body + b" ")
            )
        self.assertEqual(caught.exception.status, 503)

    def resource_context(self, dataset_url: str):
        return [
            {
                "resource_id": "11111111-1111-4111-8111-111111111111",
                "name": "氣候資料.csv",
                "format": "CSV",
                "url": dataset_url
                + "/resource/11111111-1111-4111-8111-111111111111",
                "columns": ["觀測日期", "氣溫"],
                "matching_columns": [1],
                "excerpt": "",
            },
            {
                "resource_id": "22222222-2222-4222-8222-222222222222",
                "name": "氣候報告.pdf",
                "format": "PDF",
                "url": dataset_url
                + "/resource/22222222-2222-4222-8222-222222222222",
                "columns": [],
                "excerpt": "氣候觀測摘要。",
            },
        ]

    def test_website_preserves_cards_with_resource_context(self):
        for enriched in (False, True):
            with self.subTest(enriched=enriched):
                value = self.search_response()
                card = value["search"]["cards"][0]
                context = (
                    self.resource_context(card["url"]) if enriched else []
                )
                value["search"]["cards"][0]["resource_context"] = context
                result = self.invoke(
                    lambda _request: httpx.Response(200, json=value)
                )
                self.assertEqual(result.model_dump(), value)

    def test_twenty_maximum_utf8_cards_fit_response_bound(
        self,
    ):
        value = self.search_response()
        template = value["search"]["cards"][0]
        prefix = "https://data.depositar.io/dataset/"
        slug_chars = 2048 - len(prefix) - len("/resource/") - 36
        wide = "\U0001f30d"
        # Escaped characters fill the link with a name of valid length.
        escaped = quote(wide)
        count, rest = divmod(slug_chars - 2, len(escaped))
        cards = []
        for index in range(1, 21):
            dataset_url = f"{prefix}{escaped * count}{'a' * rest}{index:02d}"
            resources = []
            for resource_index in range(1, 4):
                identifier = (
                    f"{index:08x}-1111-4111-8111-{resource_index:012x}"
                )
                resources.append(
                    {
                        "resource_id": identifier,
                        "name": wide * 160,
                        "format": "CSV",
                        "url": dataset_url + "/resource/" + identifier,
                        "columns": [wide * 128] * 16,
                        "excerpt": "",
                    }
                )
                self.assertEqual(len(resources[-1]["url"]), 2048)
            cards.append(
                {
                    **template,
                    "rank": index,
                    "dataset_id": f"{index:08x}-0000-4000-8000-000000000000",
                    "url": dataset_url,
                    "resource_context": resources,
                }
            )
        value["search"].update(
            cards=cards,
            candidate_count=20,
            condition_counts={
                "match": 0,
                "unknown": 20,
                "outside": 0,
                "not_checked": 0,
            },
        )
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        )
        self.assertGreater(len(raw), 256 * 1024)
        self.assertLess(len(raw), MAX_TURN_RESPONSE_BYTES)
        result = self.invoke(lambda _request: httpx.Response(200, content=raw))
        self.assertEqual(result.model_dump(), value)

    def test_extreme_facets_fit_the_website_with_all_twenty_cards(self):
        selected = "🌍" * 512
        response, rows, counts = self.extreme_facet_response(selected)
        self.assertEqual(200, response.status_code)
        self.assertLess(len(response.content), MAX_TURN_RESPONSE_BYTES - 32768)
        result = self.invoke(
            lambda _request: httpx.Response(200, content=response.content)
        )
        search = result.search
        self.assertCountEqual(
            [row["dataset_id"] for row in rows],
            [card.dataset_id for card in search.cards],
        )
        self.assertEqual(
            list(range(1, 21)), [card.rank for card in search.cards]
        )
        for field, options in search.facets.items():
            self.assertGreater(len(options), 0)
            self.assertLessEqual(len(options), 32)
            self.assertEqual(
                sorted((o.count for o in options), reverse=True),
                [o.count for o in options],
            )
            for option in options:
                self.assertEqual(counts[field][option.value], option.count)
        self.assertIn(
            (selected, 0),
            [(o.value, o.count) for o in search.facets["data_type"]],
        )
        self.assertEqual(20, search.facets["data_type"][0].count)
        upstream = FakeUpstream()
        with (
            patch.object(upstream, "turn", return_value=result),
            ASGITestClient(create_app(SETTINGS, upstream)) as client,
        ):
            headers = {"Origin": ORIGIN}
            token = client.post(
                "/api/session", json={}, headers=headers
            ).json()["token"]
            visitor = client.post(
                "/api/turn",
                json={"query": "氣候", "version": 0, "top_k": 20},
                headers={**headers, "Authorization": "Bearer " + token},
            )
            self.assertEqual(200, visitor.status_code)
            self.assertEqual(
                len(visitor.json()["result"]["search"]["cards"]), 20
            )

    def test_compact_selected_facet_preserves_the_exact_website_choice(self):
        selected = "🌍" * 512
        response, _, _ = self.extreme_facet_response(selected, format_limit=6)
        self.assertEqual(200, response.status_code)
        self.assertLessEqual(len(response.content), MAX_TURN_RESPONSE_BYTES)
        wire = response.json()
        options = wire["search"]["facets"]["data_type"]
        self.assertEqual([{"selected": 0, "count": 0}], options)
        result = self.invoke(
            lambda _request: httpx.Response(200, content=response.content)
        )
        self.assertEqual(
            [3] * 20, [len(c.resource_context) for c in result.search.cards]
        )
        self.assertEqual(
            [{"value": selected, "count": 0}],
            [
                option.model_dump()
                for option in result.search.facets["data_type"]
            ],
        )
        options[0]["selected"] = 1
        with self.assertRaises(UpstreamError):
            self.invoke(lambda _request: httpx.Response(200, json=wire))

    def extreme_facet_response(self, selected: str, *, format_limit: int = 9):
        backend = ConversationFixture()
        conditions = {"data_type": formats(exclude=[selected])}
        backend.plan = {"kind": "refine", "topic": "氣候"}
        backend.retrieval = report("氣候", count=1, conditions=conditions)
        rows = backend.retrieval["results"]
        template = rows.pop()
        metadata = {}
        counts = {field: Counter() for field in CATALOG_FIELDS}
        for i in range(20):
            row = self.extreme_facet_row(template, i)
            row["resource_formats"] = row["resource_formats"][:format_limit]
            rows.append(row)
            values = row.pop("catalog_values")
            metadata[row["dataset_id"]] = values
            for field, labels in values.items():
                counts[field].update(labels)
        with (
            patch.object(
                EditConditions,
                "catalog_values",
                return_value={
                    **{field: set(values) for field, values in counts.items()},
                    "data_type": {*counts["data_type"], selected},
                },
            ),
            patch(
                "depositarai.api.shared.catalog.read_facet_bundle",
                return_value=facet_bundle(metadata),
            ),
        ):
            fixture = ConversationHTTPFixture(
                self, backend, rerank_enabled=False
            )
            self.assertEqual(200, fixture.ready().status_code)
            response = fixture.turn(
                query="找氣候資料",
                state={"topic": "氣候", **conditions},
                top_k=20,
            )
        return response, rows, counts

    def test_facets_preserve_each_card_that_fits_without_facets(self):
        backend = ConversationFixture()
        fixture = ConversationHTTPFixture(self, backend, rerank_enabled=False)
        backend.retrieval = report("氣候", count=1)
        rows = backend.retrieval["results"]
        template = rows.pop()
        metadata = {}
        for i in range(20):
            row = self.extreme_facet_row(template, i)
            metadata[row["dataset_id"]] = row.pop("catalog_values")
            rows.append(row)

        baseline = fixture.turn(query="找氣候資料", top_k=20)
        self.assertEqual(200, baseline.status_code)
        self.assertGreater(
            len(baseline.content), MAX_TURN_RESPONSE_BYTES - 32768
        )
        self.assertLessEqual(len(baseline.content), MAX_TURN_RESPONSE_BYTES)
        expected = self.invoke(
            lambda _request: httpx.Response(200, content=baseline.content)
        ).search.cards
        self.assertEqual(20, len(expected))

        with patch(
            "depositarai.api.shared.catalog.read_facet_bundle",
            return_value=facet_bundle(metadata),
        ):
            facet_fixture = ConversationHTTPFixture(
                self, backend, rerank_enabled=False
            )
            self.assertEqual(200, facet_fixture.ready().status_code)
            with_facets = facet_fixture.turn(query="找氣候資料", top_k=20)
        self.assertEqual(200, with_facets.status_code)
        actual = self.invoke(
            lambda _request: httpx.Response(200, content=with_facets.content)
        ).search.cards
        for old, new in zip(expected, actual, strict=True):
            with self.subTest(rank=old.rank):
                self.assertEqual(old, new)

    def test_embedding_failure_returns_keyword_cards_with_relevance_bands(
        self,
    ):
        rows = report("氣候", count=2)["results"]
        for row in rows:
            row.update(
                title="氣候觀測",
                organization_id="org-fixture",
                organization_title="測試機構",
                notes="",
            )
        documents = {row["dataset_id"]: row for row in rows}
        display = {
            "remarks": "以每月觀測值彙整",
            "resources": [
                {
                    "id": "climate-2021",
                    "name": "climate-2021.csv",
                    "description": "",
                    "url": "https://archive.example.test/climate-2021.csv",
                },
                {"id": "records", "name": "原始觀測紀錄", "description": ""},
            ],
        }
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64,
            condition_metadata={
                key: condition_document() for key in documents
            },
        )

        class KeywordIndex(retrieval_index.IndexClient):
            by_id = documents

            def __init__(self):
                pass

            def retrieve(
                self,
                _query: str,
                _conditions: dict[str, Any],
                branch: str,
                _vector: Sequence[float] | None,
            ):
                if branch != "lexical":
                    raise AssertionError(
                        "vector lookup after embedding failure"
                    )
                return [(key, 1.0) for key in documents]

        class Worker(LocalBackend):
            def dispatch(self, operation: str, payload: dict[str, Any]):
                return retrieval_index.retrieve_from_index(
                    payload, fixture.settings
                )

        class Backend(ConversationFixture):
            async def call(
                self, operation: str, payload: dict[str, Any], timeout: float
            ):
                if operation == "retrieve":
                    return await Worker().call(operation, payload, timeout)
                if operation == "rerank":
                    return rank_scores([2.0, -8.0])
                return await super().call(operation, payload, timeout)

        with (
            patch.object(
                retrieval_index, "sealed_bundle", return_value=bundle
            ),
            patch.object(
                retrieval_index,
                "catalog_display_metadata",
                return_value=dict.fromkeys(documents, display),
            ),
            patch.object(
                retrieval_index, "IndexClient", return_value=KeywordIndex()
            ),
            patch.object(
                retrieval_index,
                "service_address",
                side_effect=OSError("embedding unavailable"),
            ) as resolve,
        ):
            fixture = ConversationHTTPFixture(self, Backend())
            response = fixture.turn(top_k=2)
        resolve.assert_called_once_with("filtered-embedding", 11434)
        self.assertEqual(200, response.status_code, response.text)
        search = self.browser_budget_response(fixture, response)["search"]
        self.assertEqual(["vector_recall_unavailable"], search["warnings"])
        self.assertEqual("applied", response.json()["search"]["rerank_status"])
        self.assertEqual(1, search["relevant_count"])
        self.assertEqual(
            list(documents), [c["dataset_id"] for c in search["cards"]]
        )
        first, second = (card["presentation"] for card in search["cards"])
        self.assertRegex(first["duplicate_key"], r"^[0-9a-f]{64}$")
        self.assertEqual(
            {
                "summary": {"source": "remarks", "text": "以每月觀測值彙整"},
                "filename_years": [2021],
                "missing_links": ["原始觀測紀錄"],
                "duplicate_key": first["duplicate_key"],
            },
            first,
        )
        self.assertEqual(first, second)

    def test_maximum_catalog_labels_fit_worker_api_and_website(self):
        template = report("氣候", count=1)["results"][0]
        rows = [self.extreme_facet_row(template, i) for i in range(20)]
        documents = {row["dataset_id"]: row for row in rows}
        metadata = {
            key: {
                **condition_document("2020", "2025"),
                **row["catalog_values"],
            }
            for key, row in documents.items()
        }
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64, condition_metadata=metadata
        )
        hits = [
            SimpleNamespace(id=key, score=row["rank_fusion_score"])
            for key, row in documents.items()
        ]
        branches = dict.fromkeys(("lexical", "vector"), documents)
        display = {
            key: {
                "resources": [
                    {"id": "file", "name": "無連結來源", "description": ""}
                ]
                * 256,
                "citation": {"author": "𠀀" * 512, "version": "版" * 512},
            }
            for key in documents
        }
        envelopes = []

        class Worker(LocalBackend):
            def dispatch(self, operation: str, payload: dict[str, Any]):
                envelope = retrieval_index.retrieve_from_index(
                    payload, fixture.settings
                )
                envelopes.append(envelope)
                return envelope

        class Backend(ConversationFixture):
            async def call(
                self, operation: str, payload: dict[str, Any], timeout: float
            ):
                if operation == "retrieve":
                    return await Worker().call(operation, payload, timeout)
                return await super().call(operation, payload, timeout)

        with (
            patch.object(
                retrieval_index, "sealed_bundle", return_value=bundle
            ),
            patch.object(
                retrieval_index,
                "catalog_display_metadata",
                return_value=display,
            ),
            patch.object(
                retrieval_index,
                "IndexClient",
                return_value=SimpleNamespace(by_id=documents),
            ),
            patch(
                "depositarai.api.retrieval.pipeline.retrieve_with_embedding",
                return_value=(hits, branches, False),
            ),
            patch(
                "depositarai.api.shared.catalog.read_facet_bundle",
                return_value=facet_bundle(metadata),
            ),
        ):
            fixture = ConversationHTTPFixture(
                self, Backend(), rerank_enabled=False
            )
            self.assertEqual(200, fixture.ready().status_code)
            response = fixture.turn(top_k=20)
        (envelope,) = envelopes
        self.assertLessEqual(
            len(json.dumps(envelope, ensure_ascii=False).encode()),
            MAX_WORKER_BYTES,
        )
        self.assertTrue(
            all("catalog_values" not in r for r in envelope["results"])
        )
        self.assertEqual(200, response.status_code, response.text[:500])
        self.assertGreater(len(response.content), MAX_TURN_RESPONSE_BYTES)
        self.assertLessEqual(
            len(response.content),
            MAX_TURN_RESPONSE_BYTES
            + MAX_TURN_LANGUAGE_BYTES
            + MAX_TURN_CITATION_BYTES
            + sum(
                card_presentation_bytes(row["presentation"])
                for row in envelope["results"]
            ),
        )
        result = self.browser_budget_response(fixture, response)
        self.assertEqual("ok", result["status"])
        self.assertEqual(
            [display[key]["citation"] for key in documents],
            [card["citation"] for card in result["search"]["cards"]],
        )
        self.assertEqual(
            list(documents),
            [c["dataset_id"] for c in result["search"]["cards"]],
        )
        self.assertEqual(
            [3] * 20,
            [len(c["resource_context"]) for c in result["search"]["cards"]],
        )
        self.assertEqual(
            [metadata[key]["language"] for key in documents],
            [card["language"] for card in result["search"]["cards"]],
        )
        self.assertEqual(
            [["無連結來源"] * 256] * 20,
            [
                card["presentation"]["missing_links"]
                for card in result["search"]["cards"]
            ],
        )

    def browser_budget_response(
        self, fixture: ConversationHTTPFixture, response: httpx.Response
    ):
        settings = replace(SETTINGS, key_file=fixture.key_file)
        factory = httpx.AsyncClient
        with ASGITestClient(create_app(settings, Upstream(settings))) as web:
            headers = {"Origin": ORIGIN}
            opened = web.post("/api/session", json={}, headers=headers)
            self.assertEqual(200, opened.status_code, opened.text)
            headers["Authorization"] = "Bearer " + opened.json()["token"]
            transport = httpx.MockTransport(
                lambda _request: httpx.Response(200, content=response.content)
            )
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=transport, **kwargs
                ),
            ):
                reply = web.post(
                    "/api/turn",
                    json={"query": "找氣候資料", "version": 0, "top_k": 20},
                    headers=headers,
                )
        self.assertEqual(200, reply.status_code, reply.text[:500])
        self.assertLessEqual(
            len(reply.content),
            MAX_TURN_RESPONSE_BYTES
            + MAX_TURN_LANGUAGE_BYTES
            + MAX_TURN_PRESENTATION_BYTES
            + MAX_TURN_CITATION_BYTES,
        )
        return reply.json()["result"]

    def extreme_facet_row(self, template: dict[str, Any], i: int):
        prefix = "https://data.depositar.io/dataset/"
        length = 2048 - len(prefix) - len("/resource/") - 36
        suffix = f"{i:02d}"
        wide_chars, ascii_chars = divmod(length - len(suffix), 12)
        slug = "🌍" * wide_chars + "a" * ascii_chars + suffix
        url = prefix + quote(slug, safe="")
        wide = "🌊"
        values = {
            field: [wide * 505 + f"{i:03d}-{j:03d}" for j in range(count)]
            for field, count in (
                ("publisher", 1),
                ("data_type", 64),
                ("language", 32),
                ("licence", 2),
            )
        }
        values["data_type"][0] = "潮位"
        # Only a step of the catalog writes these values.
        values["file_access"] = ["available"]
        contexts = []
        for j in range(3):
            identifier = f"{i:08x}-1111-4111-8111-{j:012x}"
            contexts.append(
                {
                    "resource_id": identifier,
                    "name": wide * 160,
                    "format": "CSV",
                    "url": url + "/resource/" + identifier,
                    "columns": [wide * 128] * 16,
                    "excerpt": "",
                }
            )
        return {
            **template,
            "dataset_id": f"{i:08x}-0000-4000-8000-000000000000",
            "url": url,
            "name": slug,
            "title": wide * 512,
            "notes": wide * 2000,
            "organization_title": values["publisher"][0],
            "resource_formats": [wide * 126 + f"{n:02d}" for n in range(9)],
            "resource_count": 3,
            "resource_context": contexts,
            "rank_fusion_score": 1.0 / (i + 1),
            "catalog_values": values,
        }

    def test_missing_or_invalid_resource_context_rejects_upstream(self):
        dataset_url = self.search_response()["search"]["cards"][0]["url"]
        csv, pdf = self.resource_context(dataset_url)
        for context in (
            None,
            [csv, pdf, csv, pdf],
            [{**csv, "name": "x" * 161}],
            [{**csv, "columns": ["x" * 129]}],
            [{**csv, "columns": ["x"] * 33}],
            [{**csv, "columns": ["x" * 128] * 17}],
            [{**pdf, "excerpt": "x" * 321}],
            [{**csv, "excerpt": "prose in a CSV field"}],
            [{**pdf, "columns": ["not a PDF column"]}],
            [{**csv, "url": "https://untrusted.example/file.csv"}],
            [
                {
                    **csv,
                    "url": csv["url"].replace(
                        "/dataset/", "/dataset/another-"
                    ),
                }
            ],
            [{**csv, "resource_id": "not-a-resource-id"}],
            [{**csv, "extra": "not-in-the-contract"}],
        ):
            with self.subTest(context=context):
                value = self.search_response()
                card = value["search"]["cards"][0]
                if context is None:
                    del card["resource_context"]
                else:
                    card["resource_context"] = context
                with self.assertRaises(UpstreamError) as caught:
                    self.invoke(
                        lambda _request: httpx.Response(200, json=value)
                    )
                self.assertEqual(caught.exception.status, 503)

    def test_missing_or_inconsistent_dataset_coverage_rejects_upstream(self):
        for coverage in (
            None,
            {"start": None, "end": None, "status": "complete"},
            {"start": "2024", "end": "2024", "status": "partial"},
            {"start": "2024", "end": None, "status": "absent"},
            {"start": 2024, "end": None, "status": "partial"},
            {"start": "2024", "end": "2024", "status": "estimated"},
            {"start": "2024-13", "end": "2025", "status": "complete"},
            # A title's period is always complete; no other source exists.
            {
                "start": "2024",
                "end": None,
                "status": "partial",
                "source": "title",
            },
            {
                "start": "2024",
                "end": "2024",
                "status": "complete",
                "source": "file",
            },
            {
                "start": "2024",
                "end": "2024",
                "status": "complete",
                "source": None,
            },
        ):
            with self.subTest(coverage=coverage):
                value = self.search_response()
                card = value["search"]["cards"][0]
                if coverage is None:
                    del card["temporal_coverage"]
                else:
                    card["temporal_coverage"] = coverage
                with self.assertRaises(UpstreamError) as caught:
                    self.invoke(
                        lambda _request: httpx.Response(200, json=value)
                    )
                self.assertEqual(caught.exception.status, 503)

    def test_removed_search_fields_are_rejected_instead_of_ignored(self):
        value = self.search_response()
        for field, previous in (
            ("answer", {"status": "not_requested", "match": None}),
            ("planning_status", "ready"),
            ("clarification", None),
        ):
            with (
                self.subTest(field=field),
                self.assertRaises(UpstreamError) as caught,
            ):
                self.invoke(
                    lambda _request: httpx.Response(
                        200,
                        json={
                            **value,
                            "search": {**value["search"], field: previous},
                        },
                    )
                )
            self.assertEqual(caught.exception.status, 503)

    def test_redirect_never_followed(self):
        calls = []

        def handler(request: httpx.Request):
            calls.append(request)
            return httpx.Response(
                307, headers={"Location": "https://evil.test"}
            )

        with self.assertRaises(UpstreamError):
            self.invoke(handler)
        self.assertEqual(len(calls), 1)

    def test_oversized_reply_finishes_reader_before_closing_response(self):
        closed_at_cleanup = []

        class OversizedReply(httpx.Response):
            async def aiter_bytes(self, chunk_size: int | None = None):
                try:
                    yield b"x" * (api.MAX_TURN_DOWNLOAD_BYTES + 1)
                finally:
                    closed_at_cleanup.append(self.is_closed)

        with self.assertRaises(UpstreamError):
            self.invoke(
                lambda request: OversizedReply(
                    200, stream=httpx.ByteStream(b"")
                )
            )
        self.assertEqual([False], closed_at_cleanup)

    def test_oversized_or_malformed_response(self):
        for content in (
            b"x" * (MAX_TURN_RESPONSE_BYTES + 1),
            b"not json",
            b'{"status":"ok","status":"rejected"}',
        ):
            with (
                self.subTest(size=len(content)),
                self.assertRaises(UpstreamError),
            ):
                self.invoke(
                    lambda _request: httpx.Response(200, content=content)
                )

    def test_timeout_is_sanitized(self):
        def handler(_request: httpx.Request):
            raise httpx.ReadTimeout("internal secret")

        with self.assertRaises(UpstreamError) as caught:
            self.invoke(handler)
        self.assertNotIn("secret", str(caught.exception))

    def test_busy_and_inconsistent_status(self):
        with self.assertRaises(UpstreamError) as caught:
            self.invoke(lambda _request: httpx.Response(429))
        self.assertEqual(caught.exception.status, 429)
        with self.assertRaises(UpstreamError) as caught:
            self.invoke(lambda _request: httpx.Response(422))
        self.assertEqual(caught.exception.status, 503)
        value = TurnResponse(
            status="unavailable",
            message="暫停",
            state=SearchState(),
            revision="a" * 40,
        ).model_dump()
        with self.assertRaises(UpstreamError):
            self.invoke(lambda _request: httpx.Response(200, json=value))

    def test_eligibility_reply_at_the_byte_limit(self):
        body = b'{"status":"eligible"}'.ljust(256)
        factory = httpx.AsyncClient
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, content=body)
        )
        with (
            patch(
                "depositarai.website_backend.upstream.read_secret",
                return_value="1" * 64,
            ),
            patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **options: factory(
                    transport=transport, **options
                ),
            ),
        ):
            self.assertTrue(asyncio.run(Upstream(SETTINGS).eligible(IDS[:1])))


class PrivateUpstreamTLSTests(unittest.TestCase):
    """Actual local TLS proves private trust never disables identity
    checking.
    """

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-web-ca-test-"
        )
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)

        def openssl(*args: str | Path):
            subprocess.run(
                ["openssl", *args],
                cwd=cls.root,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                timeout=15,
            )

        for name in ("ca", "wrong-ca"):
            openssl(
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                name + ".key",
                "-out",
                name + ".pem",
                "-days",
                "1",
                "-subj",
                "/CN=isolated-" + name,
                "-addext",
                "basicConstraints=critical,CA:TRUE",
                "-addext",
                "keyUsage=critical,keyCertSign,cRLSign",
            )
        openssl(
            "req",
            "-new",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            "server.key",
            "-out",
            "server.csr",
            "-subj",
            "/CN=127.0.0.1",
        )
        (cls.root / "server.ext").write_text(
            "subjectAltName=IP:127.0.0.1\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
        )
        openssl(
            "x509",
            "-req",
            "-in",
            "server.csr",
            "-CA",
            "ca.pem",
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-out",
            "server.pem",
            "-days",
            "1",
            "-extfile",
            "server.ext",
        )
        cls.key_file = cls.root / "api-key"
        cls.key_file.write_text("1" * 64 + "\n")
        cls.key_file.chmod(0o600)
        cls.requests = []
        body = json.dumps(
            TurnResponse(
                status="rejected",
                message="isolated TLS fixture",
                state=SearchState(),
                revision="a" * 40,
            ).model_dump()
        ).encode()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any):
                pass

            def do_POST(self):
                cls.requests.append(
                    (self.path, self.headers.get("Authorization"))
                )
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(cls.server.server_close)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(
            cls.root / "server.pem", cls.root / "server.key"
        )
        cls.server.socket = context.wrap_socket(
            cls.server.socket, server_side=True
        )
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.settings = WebSettings(
            ORIGIN,
            f"https://127.0.0.1:{cls.server.server_port}",
            cls.key_file,
            upstream_ca_file=cls.root / "ca.pem",
        )

    def setUp(self):
        self.requests.clear()

    def test_private_ca_allows_tls_turn_without_environment_proxy_or_ca(self):
        with patch.dict(
            os.environ,
            {
                "HTTPS_PROXY": "http://127.0.0.1:1",
                "SSL_CERT_FILE": str(self.root / "wrong-ca.pem"),
            },
        ):
            result = asyncio.run(
                Upstream(self.settings).turn({"query": "氣候"})
            )
        self.assertEqual(result.status, "rejected")
        self.assertEqual(self.requests, [("/v1/turn", "Bearer " + "1" * 64)])

    def test_missing_or_wrong_ca_rejects_tls_before_sending_service_key(self):
        for ca in (None, self.root / "wrong-ca.pem"):
            with (
                self.subTest(ca=ca),
                patch.dict(
                    os.environ, {"SSL_CERT_FILE": str(self.root / "ca.pem")}
                ),
                self.assertRaises(UpstreamError),
            ):
                asyncio.run(
                    Upstream(replace(self.settings, upstream_ca_file=ca)).turn(
                        {"query": "氣候"}
                    )
                )
            self.assertEqual(self.requests, [])

    def test_private_ca_does_not_disable_hostname_verification(self):
        settings = replace(
            self.settings,
            upstream=f"https://localhost:{self.server.server_port}",
        )
        with self.assertRaises(UpstreamError):
            asyncio.run(Upstream(settings).turn({"query": "氣候"}))
        self.assertEqual(self.requests, [])

    def test_missing_or_invalid_ca_fails_before_serving(self):
        invalid = self.root / "invalid.pem"
        invalid.write_text("not a CA certificate")
        for ca in (self.root / "missing.pem", invalid, self.root):
            with self.subTest(ca=ca), self.assertRaises(OSError):
                Upstream(replace(self.settings, upstream_ca_file=ca))
        self.assertEqual(self.requests, [])
