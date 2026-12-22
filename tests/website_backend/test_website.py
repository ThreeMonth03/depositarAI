"""RAM session isolation, same-origin boundary, failure atomicity and
deadlines.
"""

import asyncio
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
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

import httpx
import pytest

from search import eligibility
from search.api.conversation.app import create_app as create_api
from search.api.conversation.condition_edits import ConditionEditRequest
from search.api.conversation.engine import ConversationEngine
from search.api.conversation.planner_models import ClarificationOptions
from search.api.conversation.public_replies import MESSAGES, OverviewResponse
from search.api.conversation.turn_replies import (
    TRACE_ONLY,
    BrowserTurnResponse,
    TurnResponse,
)
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.api.retrieval import index as retrieval_index
from search.api.retrieval.engine import RetrievalEngine
from search.api.retrieval.metadata import (
    MAX_TURN_LANGUAGE_BYTES,
    MAX_TURN_PRESENTATION_BYTES,
    card_presentation_bytes,
)
from search.api.shared.admission import Busy, FairQueue, ScoreSession
from search.api.shared.backend import MAX_WORKER_BYTES, LocalBackend
from search.api.shared.config import Settings
from search.operations.shared.paths import repository_root
from search.planning.contract import checked_query
from search.reranker.contract import rank_scores
from search.web import site_notice
from search.web.app import WebBoundary, create_app
from search.web.identity import EdgeIdentity
from search.web.origin import NATIVE_PUBLIC_PREFIX, OPERATOR_PREFIX
from search.web.public_models import PublicConditionTools
from search.web.public_reply import data_version, filter_headers
from search.web.sessions import SessionError, Sessions
from search.web.upstream import (
    MAX_TURN_RESPONSE_BYTES,
    Upstream,
    UpstreamError,
    WebSettings,
)
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    ConversationHTTPFixture,
    browse_bundle,
    condition_document,
    formats,
    include,
    report,
    result,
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
    FakeUpstream as FakeUpstream,
)
from tests.support.web_support import (
    plain_search,
)

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class PublicReplyUpstream(FakeUpstream):
    async def turn(self, *args, **kwargs):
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

    async def overview(self, _payload, **_kwargs):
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

    def post_turn(self, *, path="/api/turn"):
        return self.client.post(
            path,
            json={"query": "河川水質", "version": 0},
            headers=self.headers,
        )

    def assert_public_turn(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(
            set(value),
            {"version", "result", "context_used", "trace", "interaction"}
            | (
                {"condition_tools"}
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
        self.assertNotIn("X-Search-Condition-Tools", response.headers)
        return value

    def test_live_and_legacy_recovery_use_the_same_projection(self):
        live = self.assert_public_turn(self.post_turn())
        session = self.store.get(self.token)
        stored = session.last_turn
        self.assertIn("revision", stored.result)
        stored.result["state"]["formats"]["worker_name"] = "internal"
        stored.context_used["internal_clock"] = "internal"
        recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(self.assert_public_turn(recovered), live)
        self.assertEqual(len(self.upstream.calls), 1)

    def test_public_recovery_projects_catalog_groups_and_facet_values(self):
        live = self.post_turn()
        self.assert_public_turn(live)
        tools = live.json()["condition_tools"]
        self.assertEqual(4, tools["max_catalog_values"])
        stored = self.store.get(self.token).last_turn.result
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
        from search.api.conversation.public_replies import OverviewRequest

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
            "choices": [
                {"id": "b" * 64, "label": "2024", "revision": "internal"}
            ],
            "formats": ["CSV"],
            "min_year": 1900,
            "max_year": 2100,
            "max_formats": 4,
        }
        public = PublicConditionTools.model_validate(value).model_dump(
            exclude_unset=True
        )
        self.assertEqual({"time": "a" * 64}, public["ids"])
        self.assertEqual(
            [{"id": "b" * 64, "label": "2024"}], public["choices"]
        )
        headers = {
            "x-search-condition-tools": "{}",
            "x-bff-revision": "internal",
            "retry-after": "2",
        }
        filter_headers(headers)
        self.assertEqual({"retry-after": "2"}, headers)


class SessionTests(unittest.TestCase):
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

    def turn(self, **kwargs):
        return self.client.post(
            "/api/turn",
            json={"query": "氣候", "version": 0, **kwargs},
            headers=self.headers,
        )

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
        self.assertNotIn("messages", self.upstream.calls[-1])

    def test_catalog_followups_use_session_card_order_and_focus(self):
        backend = ConversationFixture()
        settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
        )
        engine = ConversationEngine(settings, backend)
        calls = []

        async def run(payload, *_args, **_kwargs):
            calls.append(payload)
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        first_record = result(1, 1.0)
        second_record = result(2, 0.5)
        bundle = SimpleNamespace(
            documents=[first_record, second_record],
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
                "search.api.conversation.catalog_answers.sealed_bundle",
                return_value=bundle,
            ),
            patch(
                "search.api.conversation.catalog_answers.catalog_display_metadata",
                return_value={
                    key: {"resources": value} for key, value in corpus.items()
                },
            ),
        ):
            first = self.turn(query="河岸植物清冊")
            self.assertEqual(200, first.status_code)
            self.assertNotIn("previous_dataset_ids", calls[0])
            backend.plan = {
                "action": "ask_about_identified_record",
                "record_rank": 2,
            }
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

    def test_unsupported_notice_and_kept_conditions_reach_the_browser(self):
        backend = ConversationFixture()
        backend.plan = {**PLAN, "topic": "河岸護欄", "formats": include("CSV")}
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )

        async def run(payload, *_keys):
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        limit = "檔案大小小於 36 MB"
        with patch.object(self.upstream, "turn", side_effect=run):
            first = self.turn(query="找 2018 年河岸護欄 CSV")
            backend.plan = {
                **PLAN,
                "action": "clarify",
                "topic": None,
                "reason": "unsupported_condition",
            }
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
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )

        async def run(payload, *_keys):
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        with patch.object(self.upstream, "turn", side_effect=run):
            first = self.turn(query="找海流觀測資料").json()["result"]
            previous_search = self.store.get(self.token).retrieval_text
            backend.calls.clear()
            backend.plan = {"action": "needs_file_contents", "record_rank": 1}
            second = self.turn(query="顯示這份 CSV 的 30 到 40 列", version=1)
        self.assertEqual(200, second.status_code, second.text)
        value = second.json()["result"]
        self.assertEqual(first["state"], value["state"])
        self.assertEqual(
            MESSAGES["file_contents_unavailable"], value["message"]["text"]
        )
        self.assertIsNone(value["search"])
        self.assertEqual(
            ["scope", "conversation_plan"], [op for op, *_ in backend.calls]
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

        async def run(payload, *_keys):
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

    def edit(self, edit, version=1, *, attempt=None, **extra):
        return self.client.post(
            "/api/turn",
            headers=self.headers
            if attempt is None
            else {**self.headers, "X-Search-Turn": f"{version}:{attempt}"},
            json={"edit": edit, "version": version, **extra},
        )

    def assert_edit_error(self, edit, code, status=422, **fields):
        response = self.edit(edit, **fields)
        self.assertEqual(status, response.status_code, response.text)
        self.assertEqual(code, response.json()["error"]["code"])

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
        initial = self.turn().json()["condition_tools"]["ids"][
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
        ids = first.json()["condition_tools"]["ids"]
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
        self.assertEqual(
            saved.json()["condition_tools"],
            recovered.json()["condition_tools"],
        )
        self.assertEqual(2, len(self.upstream.calls))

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
            "search.web.upstream.httpx.AsyncClient",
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

    def test_condition_choice_uses_a_server_issued_pair_in_one_turn(self):
        backend = self.use_conversation_engine()
        response = self.turn(query="同時查 2023 年的 PDF 和 2024 年的 CSV")
        self.assertEqual(200, response.status_code, response.text)
        self.assertNotIn("condition_choices", response.json()["result"])
        self.assertNotIn("retrieval_text", response.json()["result"])
        tools = response.json()["condition_tools"]
        self.assertEqual(
            ["只看 2023 年 PDF", "只看 2024 年 CSV"],
            [choice["label"] for choice in tools["choices"]],
        )
        first, second = tools["choices"]
        backend.calls.clear()
        self.assert_edit_error(
            {"op": "choose", "id": tools["ids"]["time"]},
            "invalid_condition_id",
        )
        self.assert_edit_error(
            {"op": "choose", "id": first["id"], "value": {"year": 2024}},
            "invalid_condition_edit",
        )
        chosen = self.edit({"op": "choose", "id": second["id"]})
        self.assertEqual(200, chosen.status_code, chosen.text)
        result = chosen.json()["result"]
        self.assertEqual(
            {"start": "2024", "end": "2024"}, result["state"]["time"]
        )
        self.assertEqual(formats(["CSV"]), result["state"]["formats"])
        self.assert_edit_error(
            {"op": "choose", "id": first["id"]},
            "invalid_condition_id",
            version=2,
        )
        calls = [op for op, _, _ in backend.calls]
        self.assertEqual(1, calls.count("retrieve"))
        self.assertNotIn("scope", calls)
        self.assertNotIn("conversation_plan", calls)

    def test_condition_edit_does_not_accept_client_state_or_arbitrary_values(
        self,
    ):
        ids = self.turn().json()["condition_tools"]["ids"]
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
            {"group": "time", "start_year": 1899, "end_year": None},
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
        tools = first.json()["condition_tools"]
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
        with patch(
            "search.api.conversation.periods.sealed_bundle",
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
        self.assertIsNone(self.store.get(self.token).pending)
        self.assertEqual(["scope"], [op for op, _, _ in backend.calls])

    def test_browse_followup_retrieves_the_literal_topic_and_keeps_pdf(self):
        backend = self.use_conversation_engine()
        self.enterContext(
            patch(
                "search.api.conversation.periods.sealed_bundle",
                return_value=browse_bundle(),
            )
        )
        first = self.reference_turn("PDF only", 0)
        self.assertTrue(first.state.browse)
        backend.plan = {**PLAN, "action": "refine", "topic": None}
        backend.calls.clear()
        second = self.reference_turn("河口沙脊位移", 1)
        self.assertFalse(second.state.browse)
        self.assertEqual("河口沙脊位移", second.state.topic)
        self.assertEqual(first.state.formats, second.state.formats)
        self.assertEqual([], second.notices)
        self.assertIsNone(self.store.get(self.token).pending)
        (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual("河口沙脊位移", payload["query"])
        self.assertEqual(formats(["PDF"]), payload["conditions"]["formats"])

    def test_browse_topic_searches_despite_planner_choices(self):
        backend = self.use_conversation_engine()
        self.enterContext(
            patch(
                "search.api.conversation.periods.sealed_bundle",
                return_value=browse_bundle(),
            )
        )
        first = self.reference_turn("PDF、2020 年", 0)
        self.assertTrue(first.state.browse)
        backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": {"options": ["道路速度", "門牌異動"]},
        }
        backend.calls.clear()
        second = self.reference_turn("外海湧浪紀錄", 1)
        self.assertFalse(second.state.browse)
        self.assertEqual("外海湧浪紀錄", second.state.topic)
        self.assertEqual(first.state.formats, second.state.formats)
        self.assertEqual(first.state.time, second.state.time)
        self.assertIsNone(self.store.get(self.token).pending)
        (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual("外海湧浪紀錄", payload["query"])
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
                backend.calls.clear()
                backend.scope = {"decision": verdict}
                if verdict == "unsafe":
                    result = self.reference_turn(query, 1, "rejected")
                    self.assertEqual("unsafe", result.reason)
                    self.assertEqual(original, result.state)
                    self.assertEqual(
                        ["scope"], [op for op, *_ in backend.calls]
                    )
                else:
                    self.assert_shown_coverage_edit(
                        backend, query, original, []
                    )

    def test_shown_results_coverage_edit_applies_trailing_file_exclusion(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        backend.plan = {**PLAN, "topic": "山坡地崩塌", "formats": "clear"}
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
                    **PLAN,
                    "topic": "山坡地崩塌",
                    "formats": "clear",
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

    def assert_shown_coverage_edit(self, backend, query, original, excluded):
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
        self.assertIsNone(self.store.get(self.token).pending)
        (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual(original.topic, payload["query"])
        self.assertEqual(bounds, payload["conditions"]["time"])
        self.assertEqual(expected_files, payload["conditions"]["formats"])

    def test_search_anyway_reuses_only_the_refused_query(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        backend.plan = {**PLAN, "topic": "潮位觀測", "formats": include("CSV")}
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
        self.assertEqual(["scope"], [op for op, _, _ in backend.calls])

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

    def test_search_anyway_rejects_a_stale_refusal(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        normal = self.turn(query=query, version=1)
        self.assertEqual(200, normal.status_code, normal.text)
        self.assertEqual("rejected", normal.json()["result"]["status"])
        self.assertNotIn("search_anyway", normal.json()["result"])
        for version, status in ((1, 409), (2, 422)):
            reply = self.turn(
                query=query, version=version, search_anyway=token
            )
            self.assertEqual(status, reply.status_code, reply.text)
        self.assertEqual(
            ["scope", "scope"], [op for op, _, _ in backend.calls]
        )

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
        self.assertEqual(
            ["scope", "scope"], [op for op, _, _ in backend.calls]
        )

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
        self.assertEqual(
            ["scope", "scope"], [op for op, _, _ in backend.calls]
        )

    def test_search_anyway_preserves_planner_unsafe(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        backend.plan = {
            **PLAN,
            "action": "reject",
            "topic": None,
            "reason": "unsafe",
        }
        forced = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(200, forced.status_code, forced.text)
        self.assertEqual(
            MESSAGES["unsafe"], forced.json()["result"]["message"]["text"]
        )
        calls = [op for op, _, _ in backend.calls]
        self.assertEqual(["scope", "scope", "conversation_plan"], calls)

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

    def test_clarification_keeps_one_pending_query(self):
        self.upstream.status = "clarification_required"
        self.turn(query="最近的水質")
        self.turn(query="請再說一次", version=1)
        item = self.store.get(self.token)
        self.assertEqual(item.pending, "最近的水質")
        self.assertEqual(item.state.topic, "")
        self.upstream.status = "ok"
        self.turn(query="2025年", version=2)
        self.assertIsNone(item.pending)

    def test_excess_format_mentions_are_omitted_and_not_stored(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "JSON")
        backend.calls.clear()
        reply = self.reference_turn("列出河川資料。" + "PDF。" * 33, 1)
        self.assertEqual(original, reply.state)
        self.assertIn("檔案格式條件過多，未套用。", reply.notices)
        self.assertIsNone(self.store.get(self.token).pending)
        self.assertNotIn(
            "conversation_plan", [op for op, _, _ in backend.calls]
        )
        backend.plan = {**PLAN, "topic": "河川水質", "formats": include("PDF")}
        reply = self.reference_turn("找河川水質 PDF 資料", 2)
        self.assertEqual(["PDF"], reply.state.formats.include)

    def test_new_grounded_choices_replace_the_pending_question(self):
        backend = self.use_conversation_engine()
        clarify = {**PLAN, "action": "clarify", "topic": None}
        backend.plan = {
            **clarify,
            "reason": "ambiguous_time",
            "clarification": "month",
        }
        old = "最近的資料"
        item = self.store.get(self.token)
        item.pending, item.version = old, 1

        new = "漁船保險或海藻養殖,等我先挑"
        backend.plan = {
            **clarify,
            "reason": "missing_topic",
            "clarification": {"options": ["漁船保險", "海藻養殖"]},
        }
        result = self.reference_turn(new, 1, "clarification_required")
        self.assertIn("「漁船保險」、「海藻養殖」", result.message)
        self.assertEqual(new, self.store.get(self.token).pending)

        backend.plan = {**PLAN, "topic": "海藻養殖"}
        result = self.reference_turn("後者", 2)
        self.assertEqual("海藻養殖", result.state.topic)
        planner = [
            p for op, p, _ in backend.calls if op == "conversation_plan"
        ]
        self.assertEqual("海藻養殖", planner[-1]["query"])
        self.assertIsNone(planner[-1]["pending"])
        retrieved = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual("海藻養殖", retrieved[-1]["query"])
        self.assertIsNone(self.store.get(self.token).pending)

    def offer_paraphrased_directions(self, backend, version=0):
        source = "想比較港區的車流和人流，先問我從哪一類查起"
        options = ["道路交通量", "行人通行量"]
        backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": {"options": options},
        }
        result = self.reference_turn(source, version, "clarification_required")
        self.assertIn("「道路交通量」、「行人通行量」", result.message)
        return source, options

    def test_displayed_directions_resolve_ordinal_and_named_replies(self):
        backend = self.use_conversation_engine()
        for answer in ("第 2 個", "行人通行量"):
            with self.subTest(answer=answer):
                original = self.start_reference_session(backend, "CSV")
                source, options = self.offer_paraphrased_directions(
                    backend, version=1
                )
                item = self.store.get(self.token)
                self.assertEqual(
                    ClarificationOptions(options=options), item.pending_choice
                )
                self.assertEqual(checked_query(source), item.pending)

                backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": "行人通行量",
                }
                reply = self.reference_turn(answer, 2)
                sent = self.upstream.calls[-1]
                self.assertEqual(options[1], sent["query"])
                self.assertEqual(checked_query(source), sent["pending"])
                self.assertEqual(original.model_dump(), sent["state"])
                self.assertEqual(options[1], reply.state.topic)
                self.assertEqual(original.time, reply.state.time)
                self.assertEqual(original.formats, reply.state.formats)
                self.assertIsNone(item.pending_choice)

    def test_repeated_displayed_directions_search_the_selected_label(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        source, options = self.offer_paraphrased_directions(backend, version=1)
        backend.calls.clear()
        reply = self.reference_turn("第一個", 2)
        sent = self.upstream.calls[-1]
        self.assertEqual(options[0], sent["query"])
        self.assertEqual(checked_query(source), sent["pending"])
        self.assertEqual(options[0], reply.state.topic)
        self.assertEqual(original.time, reply.state.time)
        self.assertEqual(original.formats, reply.state.formats)
        operations = [op for op, _, _ in backend.calls]
        self.assertEqual(1, operations.count("conversation_plan"))
        self.assertEqual(1, operations.count("retrieve"))
        self.assertIsNone(self.store.get(self.token).pending_choice)

    def test_initial_direction_list_searches_the_literal_subject(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": {"options": ["道路交通量", "道路維修"]},
        }
        reply = self.reference_turn("道路交通量", 0)
        self.assertEqual("道路交通量", reply.state.topic)
        self.assertIsNotNone(reply.search)
        self.assertIsNone(self.store.get(self.token).pending_choice)
        self.assertIn("retrieve", [op for op, _, _ in backend.calls])

    def test_new_search_clears_legacy_displayed_directions(self):
        backend = self.use_conversation_engine()
        self.offer_paraphrased_directions(backend)
        backend.plan = {**PLAN, "topic": "魚塭水溫"}
        reply = self.reference_turn("改找魚塭水溫，還沒決定月份", 1)
        item = self.store.get(self.token)
        self.assertIsNone(item.pending)
        self.assertIsNone(item.pending_choice)
        self.assert_reference_does_not_guess(backend, "第一個", 2, reply.state)

    def test_displayed_literal_topics_without_a_closed_edit_can_be_chosen(
        self,
    ):
        backend = self.use_conversation_engine()
        query = "想看醫療院所或公園設施，先問我是哪一種"
        backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": {"options": ["醫療院所", "公園設施"]},
        }
        self.reference_turn(query, 0, "clarification_required")
        backend.plan = {**PLAN, "topic": "公園設施"}
        reply = self.reference_turn("第二個", 1)
        self.assertEqual("公園設施", reply.state.topic)
        self.assertEqual("公園設施", self.upstream.calls[-1]["query"])
        self.assertEqual(
            checked_query(query), self.upstream.calls[-1]["pending"]
        )

    def test_ordinal_answer_grounds_only_the_selected_format(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": {"options": ["JSON", "PDF"]},
        }
        self.reference_turn(
            "格式換成 JSON 或 PDF，讓我選", 1, "clarification_required"
        )
        self.assert_reference_does_not_guess(backend, "第六個", 2, original)
        backend.calls.clear()
        backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("PDF"),
        }
        reply = self.reference_turn("改成 PDF", 3)
        self.assertEqual(
            formats(["PDF"], exclude=["ZIP"]), reply.state.formats.model_dump()
        )
        self.assertEqual(original.time, reply.state.time)
        retrieval = next(p for op, p, _ in backend.calls if op == "retrieve")
        self.assertEqual(
            ["PDF"], retrieval["conditions"]["formats"]["include"]
        )
        self.assertIsNone(self.store.get(self.token).pending_choice)

    def test_ordinal_answer_searches_the_pending_request_subject(self):
        backend = self.use_conversation_engine()
        for reply_text, previous in (("後者", False), ("第二個", True)):
            with self.subTest(reply_text=reply_text):
                version = 0
                if previous:
                    self.start_reference_session(backend, "CSV")
                    version = 1
                backend.plan = {
                    **PLAN,
                    "action": "clarify",
                    "topic": None,
                    "reason": "missing_topic",
                    "clarification": {"options": ["XLSX", "PDF"]},
                }
                self.reference_turn(
                    "找橋樑載重，XLSX 或 PDF，讓我選",
                    version,
                    "clarification_required",
                )
                backend.calls.clear()
                self.assert_pending_subject_choice(
                    backend, reply_text, version
                )

    def test_named_and_ordinal_answers_resume_an_explicit_format_choice(self):
        backend = self.use_conversation_engine()
        for text, previous in (
            ("PDF", False),
            ("PDF", True),
            ("後者", False),
            ("後者", True),
            ("第二個", False),
            ("第二個", True),
        ):
            with self.subTest(text=text, previous=previous):
                if previous:
                    self.start_reference_session(backend, "CSV")
                else:
                    self.token = self.client.post(
                        "/api/session", json={}, headers={"Origin": ORIGIN}
                    ).json()["token"]
                    self.headers["Authorization"] = "Bearer " + self.token
                self.assert_explicit_format_choice(backend, text, previous)

    def assert_explicit_format_choice(self, backend, text, previous):
        item = self.store.get(self.token)
        query = (
            "查鳥類繫放;檔案格式從 XLSX 還是 PDF 裡挑一種"
            if previous
            else "找鳥類繫放,格式先在 XLSX 或 PDF 中選一個"
        )
        version = item.version
        backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": {"options": ["XLSX", "PDF"]},
        }
        item.pending = checked_query(query)
        item.pending_choice = ClarificationOptions(options=["XLSX", "PDF"])
        item.version += 1

        backend.plan = {**PLAN, "topic": "鳥類繫放"}
        backend.calls.clear()
        reply = self.reference_turn(text, version + 1)
        self.assertEqual("鳥類繫放", reply.state.topic)
        self.assertIsNone(reply.state.time)
        self.assertEqual(formats(["PDF"]), reply.state.formats.model_dump())
        payload = next(p for op, p, _ in backend.calls if op == "retrieve")
        self.assertEqual("鳥類繫放", payload["query"])
        self.assertEqual(formats(["PDF"]), payload["conditions"]["formats"])
        self.assertIsNone(item.pending_choice)

    def test_concrete_year_replies_work_with_a_legacy_pending_question(self):
        backend = self.use_conversation_engine()
        for first, second, answer, year in (
            ("2020 年", "2022 年", "2022 年", "2022"),
            ("西元 2023 年", "西元 2024 年", "西元 2023 年", "2023"),
            ("2017 年度", "2018 年度", "2018 年度", "2018"),
            ("二〇一九年", "二〇二〇年", "二〇一九年", "2019"),
        ):
            with self.subTest(answer=answer):
                original = self.start_reference_session(backend, "CSV")
                question = f"要 {first} 還是 {second} 的資料？"
                backend.plan = {
                    **PLAN,
                    "action": "clarify",
                    "topic": None,
                    "reason": "missing_topic",
                    "clarification": {"options": [first, second]},
                }
                item = self.store.get(self.token)
                item.pending = checked_query(question)
                item.version = 2
                item.pending_choice = ClarificationOptions(
                    options=[first, second]
                )
                backend.calls.clear()
                bounds = {"start": year, "end": year}
                backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": None,
                    "time_op": "set",
                    "time": bounds,
                }
                reply = self.reference_turn(answer, 2)
                self.assertEqual(original.topic, reply.state.topic)
                self.assertEqual(original.formats, reply.state.formats)
                self.assertEqual(bounds, reply.state.time.model_dump())
                self.assertEqual(answer, self.upstream.calls[-1]["query"])
                planner = next(
                    data
                    for op, data, _ in backend.calls
                    if op == "conversation_plan"
                )
                self.assertEqual(checked_query(question), planner["pending"])
                retrieval = next(
                    data for op, data, _ in backend.calls if op == "retrieve"
                )
                self.assertEqual(
                    {"start": f"{year}-01-01", "end": f"{year}-12-31"},
                    retrieval["conditions"]["time"],
                )

    def test_ordinal_reply_reasks_when_saved_option_order_disagrees(self):
        backend = self.use_conversation_engine()
        item = self.store.get(self.token)
        item.pending = "找飛行路徑,檔案格式從 PDF 或 CSV 裡挑一種"
        item.pending_choice = ClarificationOptions(options=["CSV", "PDF"])
        self.assert_reference_does_not_guess(
            backend, "第二個", 0, SearchState()
        )
        self.assertIsNone(self.upstream.calls[-1]["pending"])

    def assert_pending_subject_choice(self, backend, reply_text, version):
        backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("PDF"),
        }
        result = self.reference_turn(reply_text, version + 1)
        self.assertEqual("橋樑載重", result.state.topic)
        plans = [p for op, p, _ in backend.calls if op == "conversation_plan"]
        self.assertIn("橋樑載重", plans[-1]["query"])
        self.assertIn("PDF", plans[-1]["query"])
        self.assertNotIn(
            "XLSX", str(plans[-1]["pending"]) + plans[-1]["query"]
        )
        retrieved = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual(["橋樑載重"], [p["query"] for p in retrieved])
        self.assertEqual(
            formats(["PDF"], exclude=["ZIP"] if version else []),
            retrieved[-1]["conditions"]["formats"],
        )

    def test_unsupported_option_reply_reasks_without_retrieval(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": {"options": ["軌道檢查 PDF", "路面磨耗 CSV"]},
        }
        query = "請先讓我選軌道檢查 PDF 或路面磨耗 CSV"
        self.reference_turn(query, 1, "clarification_required")
        backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("CSV"),
        }
        self.assert_reference_does_not_guess(backend, "後者", 2, original)
        self.assertIsNone(self.store.get(self.token).pending)

    def use_conversation_engine(self):
        clock = patch(
            "search.web.app.utc_now", return_value="2026-09-18T00:00:00Z"
        )
        clock.start()
        self.addCleanup(clock.stop)
        backend = ConversationFixture()
        engine = ConversationEngine(
            Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/unused")),
            backend,
        )

        async def turn(payload, client=None, network=None, session=None):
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

    def test_preference_chip_round_trips_and_removes_without_filtering(self):
        with patch.object(RetrievalEngine, "supports_place", True):
            backend = self.use_conversation_engine()
            self.assert_preference_session(backend)

    def assert_preference_session(self, backend):
        self.token = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token
        topic = "coastal erosion"
        preference = f"prefer:{10002}"
        quote = {"source": "turn", "text": topic}
        backend.plan = {
            **PLAN,
            "topic": topic,
            "decisions": {
                "subject": {"operation": "set", **quote},
                "time": {"operation": "clear", **quote},
                "format": {"operation": "clear", **quote},
                "place": {
                    "operation": "set",
                    "source": "turn",
                    "text": "Yilan County",
                    "reference": "named",
                    "role": "preference",
                },
            },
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
        refine = {**PLAN, "action": "refine", "topic": None}
        vocab = {
            "publisher": frozenset({"海岸研究中心"}),
            "data_type": frozenset({"影像"}),
            "language": frozenset({"英文"}),
        }
        with patch.object(
            ConversationEngine, "catalog_values", return_value=vocab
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

        query = "只要英文資料，不要海岸研究中心的"
        backend.calls.clear()
        backend.plan = {
            **refine,
            "publisher": "clear",
            "language": include("英文"),
        }
        invalid = self.reference_turn(query, 2, status="degraded")
        plain = SearchState(topic=query.replace("，", ","))
        self.assertEqual(plain, invalid.state)
        self.assertEqual(plain, self.store.get(self.token).state)
        self.assertIn("年份或時間範圍、檔案格式、發布者", invalid.message)
        (retrieval,) = [
            payload for op, payload, _ in backend.calls if op == "retrieve"
        ]
        self.assertEqual({}, retrieval["conditions"])

        backend.plan = refine
        backend.calls.clear()
        reply = self.reference_turn(query, 3)
        self.assertEqual(plain, reply.state)
        self.assertEqual(plain, self.store.get(self.token).state)
        (retrieval,) = [
            payload for op, payload, _ in backend.calls if op == "retrieve"
        ]
        self.assertEqual({}, retrieval["conditions"])

    def reference_turn(self, query, version, status="ok"):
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

    def start_reference_session(self, backend, format_name):
        self.token = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "time_op": "set",
            "time": {"start": "2021", "end": "2021"},
            "formats": include(format_name, exclude=["ZIP"]),
        }
        return self.reference_turn(
            f"找 2021 年的河川水質資料，只要 {format_name}，不要 ZIP", 0
        ).state

    def assert_reference_does_not_guess(self, backend, query, version, state):
        backend.calls.clear()
        reply = self.reference_turn(
            query,
            version,
            "ok" if state.has_search else "clarification_required",
        )
        self.assertEqual(reply.state, state)
        self.assertEqual(self.store.get(self.token).state, state)
        if not state.has_search:
            self.assertIsNone(reply.search)
            self.assertEqual("unsupported_condition", reply.reason)
            return reply.message
        self.assertIsNotNone(reply.search)
        self.assertEqual("none", reply.reason)
        label = checked_query(query).rstrip(" .!?。！？")
        self.assertIn(f"{label}。", "".join(reply.notices))
        self.assertNotIn(
            "conversation_plan", [op for op, _, _ in backend.calls]
        )
        self.assertEqual(
            1, sum(op == "retrieve" for op, _, _ in backend.calls)
        )
        return "".join(reply.notices)

    def test_previous_format_collides_after_either_history_switches_to_json(
        self,
    ):
        backend = self.use_conversation_engine()
        requests = []
        for previous in ("CSV", "PDF"):
            with self.subTest(previous=previous):
                original = self.start_reference_session(backend, previous)
                self.assertEqual(original.formats.include, [previous])
                refine = {**PLAN, "action": "refine", "topic": None}
                backend.plan = {**refine, "formats": include("JSON")}
                json_state = self.reference_turn("改成 JSON", 1).state
                self.assertEqual(json_state.formats.include, ["JSON"])

                # A valid guessed edit would change state if it reached apply.
                backend.plan = {**refine, "formats": include(previous)}
                message = self.assert_reference_does_not_guess(
                    backend, "改回上一版", 2, json_state
                )
                self.assertIn("上一版", message)
                requests.append(self.upstream.calls[-1])

                reply = self.reference_turn(f"改成 {previous}", 3)
                self.assertEqual(reply.state, original)
                self.assertIsNone(self.upstream.calls[-1]["pending"])
                self.assertIsNone(self.store.get(self.token).pending)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0], requests[1])

    def test_unbound_ordinal_does_not_change_the_applied_roc_year(
        self,
    ):
        backend = self.use_conversation_engine()
        for short, civil in ((106, "2017"), (112, "2023")):
            with self.subTest(civil=civil):
                self.start_reference_session(backend, "CSV")
                backend.plan = {**PLAN, "action": "refine", "topic": None}
                searched = self.reference_turn(f"改成 {short} 年", 1)
                self.assertEqual(civil, searched.state.time.start)
                self.assertIn(f"西元 {civil}", "".join(searched.notices))
                self.assertIsNone(self.store.get(self.token).pending)
                backend.plan = {
                    **backend.plan,
                    "time_op": "set",
                    "time": {"start": "2010", "end": "2010"},
                }
                self.assert_reference_does_not_guess(
                    backend, "選剛才第一個", 2, searched.state
                )
                reply = self.reference_turn(f"西元 {civil} 年", 3)
                self.assertEqual(searched.state, reply.state)
                self.assertIsNone(self.store.get(self.token).pending)

    def test_reordering_the_same_options_cannot_change_the_committed_year(
        self,
    ):
        backend = self.use_conversation_engine()
        for first, second in (("2017", "2023"), ("2023", "2017")):
            with self.subTest(first=first):
                state = self.start_reference_session(backend, "CSV")
                item = self.store.get(self.token)
                # Model an older session with an unbound calendar choice.
                item.pending = f"改成 {first} 年或 {second} 年"
                backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": None,
                    "time_op": "set",
                    "time": {"start": first, "end": first},
                }
                self.assert_reference_does_not_guess(
                    backend, "選剛才第一個", 1, state
                )
                self.assertEqual(state, item.state)

    def test_colloquial_references_do_not_apply_guessed_edits(self):
        backend = self.use_conversation_engine()
        state = self.start_reference_session(backend, "JSON")
        refine = {**PLAN, "action": "refine", "topic": None}
        version = 1
        for ending in ("吧！", "就好", " 好了。", "即可", "啦？"):
            for prefix, edit in (
                ("改回上一版", {"formats": include("CSV")}),
                (
                    "第一個",
                    {
                        "time_op": "set",
                        "time": {"start": "2023", "end": "2023"},
                    },
                ),
            ):
                query = prefix + ending
                with self.subTest(query=query):
                    backend.plan = {**refine, **edit}
                    self.assert_reference_does_not_guess(
                        backend, query, version, state
                    )
                version += 1

    def test_explicit_references_to_versions_and_options_clarify(self):
        backend = self.use_conversation_engine()
        state = self.start_reference_session(backend, "JSON")
        backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("CSV"),
        }
        for version, query in enumerate(
            ("回到前一版", "改回上一個版本", "剛剛那個選項"), 1
        ):
            with self.subTest(query=query):
                self.assert_reference_does_not_guess(
                    backend, query, version, state
                )

    def test_dated_format_alternatives_resolve_an_older_pending_question(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            **PLAN,
            "topic": "水質 空氣品質",
            "formats": include("CSV", "PDF"),
        }
        item = self.store.get(self.token)
        item.pending, item.version = "最近的資料", 1
        reply = self.reference_turn(
            "找 2020 年的水質資料，格式限 CSV；"
            "或者找 2023 年的空氣品質資料，格式限 PDF",
            1,
        )
        self.assertEqual(
            ("2020", "2023"), (reply.state.time.start, reply.state.time.end)
        )
        self.assertEqual(["CSV", "PDF"], reply.state.formats.include)
        self.assertIsNone(self.store.get(self.token).pending)
        backend.calls.clear()
        relaxed = self.reference_turn("不限時間", 2)
        self.assertIsNone(relaxed.state.time)
        self.assertEqual(["CSV", "PDF"], relaxed.state.formats.include)
        self.assertEqual(
            1, sum(op == "retrieve" for op, _, _ in backend.calls)
        )

    def test_time_repair_or_omission_applies_the_stated_format_in_one_turn(
        self,
    ):
        backend = self.use_conversation_engine()
        for wording, year, last_year, notice in (
            ("2025 年到 2020 年", "2020", "2025", "已改為"),
            ("108 年", "2019", "2019", "換算為西元"),
            ("最近", None, None, "未套用的搜尋期間"),
        ):
            with self.subTest(wording=wording):
                self.start_reference_session(backend, "PDF")
                backend.calls.clear()
                backend.plan = {
                    **PLAN,
                    "topic": "河川水質",
                    "formats": include("CSV"),
                }
                reply = self.reference_turn(
                    f"找 {wording}的河川水質，只要 CSV", 1
                )
                self.assertEqual(["CSV"], reply.state.formats.include)
                self.assertIn(notice, "".join(reply.notices))
                self.assertIsNone(self.store.get(self.token).pending)
                applied = reply.search.applied_conditions
                self.assertEqual(["CSV"], applied.formats.include)
                if year:
                    self.assertEqual(f"{year}-01-01", applied.time.start)
                    self.assertEqual(f"{last_year}-12-31", applied.time.end)
                else:
                    self.assertEqual("2021-01-01", applied.time.start)
                    self.assertEqual("2021-12-31", applied.time.end)

    def test_reversed_range_replaces_pending_question_and_keeps_search(self):
        backend = self.use_conversation_engine()
        for query in (
            "改為 2024 年 9 月至 2018 年",
            "Set the date range to September 2024 back to 2018",
        ):
            with self.subTest(query=query):
                backend.scope = {"decision": "search"}
                previous = self.start_reference_session(backend, "CSV")
                session = self.store.get(self.token)
                session.pending = "最近"
                self.assertTrue(session.previous_dataset_ids)

                backend.scope = {"decision": "out_of_scope"}
                backend.calls.clear()
                offer = self.reference_turn(query, 1, "clarification_required")
                self.assertEqual("reversed_time", offer.reason)
                self.assertEqual(previous, offer.state)
                self.assertEqual(checked_query(query), session.pending)
                reply = self.reference_turn("yes", 2)
                self.assertEqual(previous.topic, reply.state.topic)
                self.assertEqual(previous.formats, reply.state.formats)
                self.assertEqual("2018", reply.state.time.start)
                self.assertEqual("2024-09", reply.state.time.end)
                self.assertIsNone(session.pending)

    def test_confirmed_reversed_coverage_edit_survives_scope_verdict(self):
        backend = self.use_conversation_engine()
        for verdict, status in (
            ("out_of_scope", "ok"),
            ("unsafe", "rejected"),
        ):
            with self.subTest(verdict=verdict):
                backend.scope = {"decision": "search"}
                previous = self.start_reference_session(backend, "CSV")
                session = self.store.get(self.token)
                self.assertTrue(session.previous_dataset_ids)
                backend.scope = {"decision": verdict}
                query = "Coverage from November 2023 to 2016"
                session.pending = checked_query(query)

                reply = self.reference_turn("yes", 1, status)
                if verdict == "unsafe":
                    self.assertEqual("unsafe", reply.reason)
                    self.assertEqual(previous, reply.state)
                    continue
                self.assertEqual(previous.topic, reply.state.topic)
                self.assertEqual(previous.formats, reply.state.formats)
                self.assertEqual("2016", reply.state.time.start)
                self.assertEqual("2023-11", reply.state.time.end)
                self.assertIsNone(session.pending)

    def test_confirmed_mixed_coverage_edit_replays_the_pending_suffixes(self):
        backend = self.use_conversation_engine()
        previous = self.start_reference_session(backend, "CSV")
        session = self.store.get(self.token)
        session.pending = checked_query(
            "把期間改成2022年6月回溯至2016年，加入 .tab，略過 .svg；優先 .dat"
        )
        backend.scope = {"decision": "out_of_scope"}
        backend.plan = {**PLAN, "topic": "土地登記", "formats": "clear"}
        backend.calls.clear()

        reply = self.reference_turn("是", 1)
        self.assertEqual(previous.topic, reply.state.topic)
        self.assertEqual(previous.formats, reply.state.formats)
        self.assertEqual("2016", reply.state.time.start)
        self.assertEqual("2022-06", reply.state.time.end)
        self.assertEqual(["tab"], reply.state.extensions.include)
        self.assertEqual(["svg"], reply.state.extensions.exclude)
        applied = reply.search.applied_conditions
        self.assertEqual(reply.state.formats, applied.formats)
        self.assertEqual(reply.state.extensions, applied.extensions)
        self.assertIn("優先 .dat", "".join(reply.notices))
        self.assertEqual(reply.state, session.state)
        self.assertIsNone(session.pending)
        self.assertNotIn(
            "conversation_plan", [op for op, _, _ in backend.calls]
        )

    def test_half_year_refines_the_committed_alternative_approximation(self):
        backend = self.use_conversation_engine()
        self.start_reference_session(backend, "CSV")
        backend.plan = {**PLAN, "action": "refine", "topic": None}
        approximation = self.reference_turn("2020年的CSV或2023年的PDF", 1)
        self.assertEqual(["CSV", "PDF"], approximation.state.formats.include)
        self.assertIsNone(self.store.get(self.token).pending)
        self.assert_half_year_answer(backend, 2, approximation.state)

    def assert_half_year_answer(self, backend, version, state):
        backend.calls.clear()
        reply = self.reference_turn("2024年上半年", version)
        half = {"start": "2024-01-01", "end": "2024-06-30"}
        self.assertEqual(
            {**state.model_dump(), "time": half}, reply.state.model_dump()
        )
        self.assertIsNone(self.store.get(self.token).pending)
        self.assertEqual(reply.state, self.store.get(self.token).state)
        self.assertEqual(
            [{"time": half, "formats": state.formats.model_dump()}],
            [
                p["conditions"]
                for op, p, _ in backend.calls
                if op == "retrieve"
            ],
        )

    def test_half_year_keeps_the_pending_new_topic_and_its_conditions(self):
        backend = self.use_conversation_engine()
        self.start_reference_session(backend, "CSV")
        backend.plan = {
            **PLAN,
            "topic": "空氣品質",
            "formats": include("JSON"),
        }
        chosen = self.reference_turn(
            "找112年的空氣品質資料，只要JSON", 1
        ).state
        self.assertEqual("空氣品質", chosen.topic)
        self.assertEqual(["JSON"], chosen.formats.include)
        self.assertEqual("2023", chosen.time.start)
        self.assertIsNone(self.store.get(self.token).pending)
        self.assert_half_year_answer(backend, 2, chosen)

    def test_legacy_pending_half_year_accepts_a_concrete_roc_year(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        self.store.get(self.token).pending = "上半年"
        backend.calls.clear()
        reply = self.reference_turn("民國113年", 1)
        self.assertEqual(
            ("2024-01-01", "2024-06-30"),
            (reply.state.time.start, reply.state.time.end),
        )
        self.assertEqual(original.formats, reply.state.formats)
        self.assertIsNone(self.store.get(self.token).pending)

    def test_disjoint_period_addition_does_not_drop_a_readable_format_edit(
        self,
    ):
        backend = self.use_conversation_engine()
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "time_op": "set",
            "time": {"start": "2010", "end": "2015"},
            "formats": include("PDF", exclude=["ZIP"]),
        }
        committed = self.reference_turn(
            "找 2010 到 2015 年的河川水質，只要 PDF，不要 ZIP", 0
        ).state
        backend.plan = {
            **backend.plan,
            "action": "refine",
            "topic": None,
            "time": {"start": "2010", "end": "2017"},
            "formats": include("CSV"),
        }
        first = self.reference_turn("再加上 2017 年，格式改成 CSV", 1)
        self.assertEqual(committed.time, first.state.time)
        self.assertEqual(["CSV"], first.state.formats.include)
        self.assertEqual(["ZIP"], first.state.formats.exclude)
        self.assertIn("2017", "".join(first.notices))
        self.assertIsNone(self.store.get(self.token).pending)
        reply = self.reference_turn("改為 2010 年到 2017 年，格式限 CSV", 2)
        self.assertEqual("2017", reply.state.time.end)
        self.assertEqual(["CSV"], reply.state.formats.include)
        self.assertIsNone(self.store.get(self.token).pending)

    def test_previous_fiscal_year_searches_the_complete_calendar_year(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "time_op": "relative",
            "relative_time": {
                "kind": "relative",
                "mode": "calendar",
                "unit": "year",
                "value": -1,
                "text": "上一年度",
            },
        }
        reply = self.reference_turn("找上一年度的河川水質資料", 0)

        expected = {"start": "2025-01-01", "end": "2025-12-31"}
        self.assertEqual(reply.reason, "none")
        self.assertIsNotNone(reply.search)
        self.assertEqual(reply.state.time.model_dump(), expected)
        self.assertEqual(self.store.get(self.token).state, reply.state)
        self.assertEqual(
            [
                payload["conditions"]["time"]
                for op, payload, _ in backend.calls
                if op == "retrieve"
            ],
            [expected],
        )

    def test_fiscal_year_retrieval_respects_title_and_quote_delimiters(self):
        backend = self.use_conversation_engine()
        cases = (
            (
                "河川水質資料，時間只限「今年度」",
                {
                    "time_op": "relative",
                    "relative_time": {
                        "kind": "relative",
                        "mode": "calendar",
                        "unit": "year",
                        "value": 0,
                        "text": "今年度",
                    },
                },
                "2026",
            ),
            (
                "找 2024 年《本年度績效》計畫的資料",
                {"time_op": "set", "time": {"start": "2024", "end": "2024"}},
                "2024",
            ),
        )
        for query, edit, year in cases:
            with self.subTest(query=query):
                self.start_reference_session(backend, "CSV")
                backend.calls.clear()
                backend.plan = {**PLAN, "topic": "河川水質", **edit}

                reply = self.reference_turn(query, 1)

                expected = {"start": f"{year}-01-01", "end": f"{year}-12-31"}
                self.assertIsNotNone(reply.search)
                self.assertEqual(
                    reply.state.time.model_dump(), edit.get("time", expected)
                )
                self.assertEqual(self.store.get(self.token).state, reply.state)
                self.assertEqual(
                    [
                        payload["conditions"]["time"]
                        for op, payload, _ in backend.calls
                        if op == "retrieve"
                    ],
                    [expected],
                )

    def test_followups_after_a_dropped_disjoint_period(self):
        backend = self.use_conversation_engine()
        period = {"start": "2010", "end": "2015"}
        unapplied = {"start": "2020", "end": "2020"}
        topic = "森林調查"
        refine = {**PLAN, "action": "refine", "topic": None}
        csv_json = formats(["CSV", "JSON"], mode="all")
        cases = (
            ("找森林調查資料", {"topic": topic}, None, None),
            (
                "只要 2010 到 2015 年",
                {**refine, "time_op": "set", "time": period},
                period,
                None,
            ),
            (
                "再加上 2020 年",
                {**refine, "time_op": "set", "time": unapplied},
                period,
                None,
            ),
            (
                "改成 CSV 和 JSON 都要",
                {
                    "action": "clarify",
                    "topic": None,
                    "time_op": "keep",
                    "time": None,
                    "formats": "keep",
                    "reason": "unsupported_condition",
                },
                period,
                csv_json,
            ),
            (
                "取消時間限制",
                {**refine, "time_op": "set", "time": unapplied},
                None,
                csv_json,
            ),
        )
        for version, (query, output, interval, files) in enumerate(cases):
            with self.subTest(query=query):
                backend.plan = {**PLAN, **output}
                backend.calls.clear()
                reply = self.reference_turn(query, version)
                expected = SearchState(
                    topic=topic, time=interval, formats=files
                )
                self.assertEqual(expected, reply.state)
                session = self.store.get(self.token)
                self.assertEqual(expected, session.state)
                self.assertIsNone(session.pending)
                sent = [
                    payload["conditions"]
                    for operation, payload, _ in backend.calls
                    if operation == "retrieve"
                ]
                if version == 2:
                    self.assertIn("2020", "".join(reply.notices))
                conditions = {}
                if interval:
                    conditions["time"] = {
                        "start": "2010-01-01",
                        "end": "2015-12-31",
                    }
                if files:
                    conditions["formats"] = files
                self.assertEqual([conditions], sent)
                applied = reply.search.applied_conditions
                self.assertEqual(
                    expected.formats, applied.formats if applied else None
                )
                actual_time = applied.time if applied else None
                self.assertEqual(
                    conditions.get("time"),
                    {"start": actual_time.start, "end": actual_time.end}
                    if actual_time
                    else None,
                )

    def test_dropped_period_keeps_explicit_format_replacements(self):
        backend = self.use_conversation_engine()
        for edit, mode, values in (
            ("格式改成 CSV 或 JSON", "any", ["CSV", "JSON"]),
            ("改成 CSV檔", "any", ["CSV"]),
            ("改成 CSV", "any", ["CSV"]),
            ("改成逗號分隔格式和 JSON 都要", "all", ["CSV", "JSON"]),
        ):
            with self.subTest(edit=edit):
                previous = self.start_reference_session(backend, "PDF")
                omitted = self.reference_turn("再加上 2015 年", 1)
                self.assertEqual(previous.time, omitted.state.time)
                self.assertIn("2015", "".join(omitted.notices))
                backend.calls.clear()
                backend.plan = {
                    **PLAN,
                    "action": "clarify",
                    "topic": None,
                    "reason": "unsupported_condition",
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
                self.assertIsNone(session.pending)

    def test_time_queries_use_expected_retrieval_dates(self):
        def interval(start, end):
            return {"time_op": "set", "time": {"start": start, "end": end}}

        def relative(text, unit="year", mode="calendar", value=-1):
            return {
                "time_op": "relative",
                "relative_time": {
                    "kind": "relative",
                    "mode": mode,
                    "unit": unit,
                    "value": value,
                    "text": text,
                },
            }

        previous_year = ("2025-01-01", "2025-12-31")
        previous_week = ("2026-09-07", "2026-09-13")
        anchored_week = ("2024-07-25", "2024-07-31")
        full_range = ("2022-01-01", "2023-12-31")
        start, end = "2022 年 1 月 1 日", "2023 年 12 月 31 日"

        # Tuples are inclusive retrieval dates with the fixed BFF clock.
        # Ambiguous periods retain the committed coverage and still search.
        cases = (
            (
                "2023 年 3 月到 5 月",
                interval("2023-03", "2023-05"),
                ("2023-03-01", "2023-05-31"),
            ),
            ("去年", relative("去年"), previous_year),
            (
                "近三年",
                relative("近三年", mode="rolling", value=3),
                ("2023-09-18", "2026-09-18"),
            ),
            (
                "2020、2021 年",
                interval("2020", "2021"),
                "ambiguous_time",
            ),
            (
                "第一季",
                interval("2026-01", "2026-03"),
                ("2026-01-01", "2026-03-31"),
            ),
            (
                "2023 年",
                interval("2023", "2023"),
                ("2023-01-01", "2023-12-31"),
            ),
            (
                "2023 年第一季",
                interval("2023-01", "2023-03"),
                ("2023-01-01", "2023-03-31"),
            ),
            (
                "找 2023 年第一季的河川水質資料",
                interval("2023-01", "2023-03"),
                ("2023-01-01", "2023-03-31"),
            ),
            (
                "2024 年 2 月 29 日",
                interval("2024-02-29", "2024-02-29"),
                ("2024-02-29", "2024-02-29"),
            ),
            (
                "2020 到 2022 年",
                interval("2020", "2022"),
                ("2020-01-01", "2022-12-31"),
            ),
            ("上一年度", relative("上一年度"), previous_year),
            (
                "找上一 年度的河川水質資料",
                relative("上一 年度"),
                previous_year,
            ),
            (
                "找上一年度的河川水質資料",
                relative("上一年度"),
                previous_year,
            ),
            (
                "找下一年度的河川水質資料",
                relative("下一年度", value=1),
                ("2027-01-01", "2027-12-31"),
            ),
            ("前一週", interval(*previous_week), previous_week),
            (
                "找前一週的河川水質資料",
                interval(*previous_week),
                previous_week,
            ),
            (
                "2024 年 8 月 1 日前一週",
                interval(*anchored_week),
                anchored_week,
            ),
            (
                "找 2024 年 8 月 1 日前一週的河川水質資料",
                interval(*anchored_week),
                anchored_week,
            ),
            ("上一年度第一季", relative("上一年度"), "ambiguous_time"),
            ("上一年度（第一季）", relative("上一年度"), "ambiguous_time"),
            ("上一年度 Q1", relative("上一年度"), "ambiguous_time"),
            (
                "上一年度與 2024 年第一季",
                relative("上一年度"),
                "ambiguous_time",
            ),
            (
                "本年度第一季",
                interval("2026-01", "2026-03"),
                ("2026-01-01", "2026-03-31"),
            ),
            (
                "找 2024 年「本年度績效」計畫的資料",
                interval("2024", "2024"),
                "ambiguous_time",
            ),
            (
                "找上一年度第一季的河川水質資料",
                relative("上一年度"),
                "ambiguous_time",
            ),
            (
                "找 2022 年到 2023 年的河川水質資料",
                interval("2022", "2023"),
                full_range,
            ),
            (
                "river quality between 2022-01-01 and 2023-12-31",
                interval(*full_range),
                full_range,
            ),
            ("找第一個流域監測站的紀錄", {}, ("2021-01-01", "2021-12-31")),
            ("找第一個流域監測站的紀錄就好", {}, ("2021-01-01", "2021-12-31")),
            (
                "找 2024 年 8 月 1 日前一週和上一年度第一季的河川水質資料",
                relative("上一年度"),
                "ambiguous_time",
            ),
            (
                "8 月 1 日前一週和上一年度第一季",
                relative("上一年度"),
                "ambiguous_time",
            ),
            (
                "找 2024 年 8 月 1 日前一週和上週的河川水質資料",
                relative("上週", unit="week"),
                "ambiguous_time",
            ),
            (
                "找前一週和 2024-08-01 前一週的河川水質資料",
                relative("前一週", unit="week"),
                "ambiguous_time",
            ),
            (
                "找 2024-08-01 前一週和民國 113 年 9 月 1 日前一週的河川水質",
                interval(*anchored_week),
                "ambiguous_time",
            ),
            (
                "找 2022 年到 2023 年和 2025 年的河川水質資料",
                interval("2025", "2025"),
                "ambiguous_time",
            ),
            (
                f"找 {start}起，至 {end}止，以及 2025 年的河川水質資料",
                interval("2025", "2025"),
                "ambiguous_time",
            ),
            (
                "找 2022 年、2023 年的河川水質資料",
                interval("2023", "2023"),
                "ambiguous_time",
            ),
            (
                f"從 {start}開始，到 {end}為止",
                interval(*full_range),
                full_range,
            ),
            *(
                (
                    f"找 {phrase}的河川水質資料",
                    interval(*full_range),
                    full_range,
                )
                for phrase in (
                    f"{start}起，至 {end}止",
                    f"{start}起至 {end}止",
                    f"{start}起、到 {end}止",
                    f"從 {start} 到 {end}",
                    f"從 {start}，到 {end}",
                    f"自 {start} 至 {end}",
                    f"自 {start}、至 {end}",
                    f"從 {start}開始，到 {end}為止",
                )
            ),
        )
        backend = self.use_conversation_engine()
        for query, edit, expected in cases:
            with self.subTest(query=query):
                committed = self.start_reference_session(backend, "CSV")
                backend.calls.clear()
                backend.plan = {**PLAN, "topic": "河川水質", **edit}
                clarifies = isinstance(expected, str)
                reply = self.reference_turn(query, 1)
                sent = [
                    payload["conditions"].get("time")
                    for op, payload, _ in backend.calls
                    if op == "retrieve"
                ]
                if clarifies:
                    self.assertEqual("none", reply.reason)
                    self.assertIsNotNone(reply.search)
                    self.assertEqual(1, len(sent))
                    self.assertEqual(committed.topic, reply.state.topic)
                    self.assertEqual(
                        self.store.get(self.token).state, reply.state
                    )
                    self.assertTrue(reply.notices)
                else:
                    self.assertEqual(reply.reason, "none")
                    self.assertIsNotNone(reply.search)
                    first, last = expected
                    interval_sent = (
                        {"start": first, "end": last} if first else None
                    )
                    self.assertEqual(sent, [interval_sent])

    def test_degraded_turn_counts_but_keeps_state_pending_and_overview(self):
        self.assertEqual(self.turn().status_code, 200)
        committed = self.store.get(self.token).state.model_dump()
        self.upstream.status = "clarification_required"
        self.turn(query="最近的水質", version=1)
        self.upstream.status = "degraded"
        response = self.turn(query="只要 CSV", version=2)
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["version"], 3)
        self.assertEqual(value["result"]["status"], "degraded")
        self.assertIsNone(value["result"]["search"]["applied_conditions"])
        self.assertNotIn("ranking", value["result"]["search"])
        item = self.store.get(self.token)
        self.assertEqual(item.state.model_dump(), committed)
        self.assertEqual(item.pending, "最近的水質")
        # No AI overview follows a plain search.
        self.assertIsNone(item.overview)
        overview = self.client.post(
            "/api/overview", json={"version": 3}, headers=self.headers
        )
        self.assertEqual(overview.status_code, 409)
        self.upstream.status = "ok"
        self.turn(query="2024", version=3)
        self.assertEqual(self.upstream.calls[-1]["state"], committed)
        self.assertEqual(self.upstream.calls[-1]["pending"], "最近的水質")

    def test_rejection_does_not_change_state(self):
        self.upstream.status = "rejected"
        self.turn()
        item = self.store.get(self.token)
        self.assertEqual(item.state.topic, "")
        self.assertIsNone(item.pending)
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
        self.assertEqual(
            self.client.post(
                "/api/turn",
                json={"query": "氣候", "version": 0},
                headers={"Origin": ORIGIN},
            ).status_code,
            401,
        )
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
        self.assertNotIn("access-control-allow-origin", headers)

    def test_json_routes_keep_their_methods_and_ignore_browser_accept(self):
        response = self.client.get("/healthz", headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        for method, path in (
            ("HEAD", "/healthz"),
            ("OPTIONS", "/api/turn"),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.request(
                    method, path, headers=self.headers
                )
                self.assertEqual(response.status_code, 405)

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
            native_public_origin=self.public_origin,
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
        self.assertEqual(426, response.status_code)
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

                async def send(message):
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

    async def test_replay_appends_headers_and_reject_keeps_its_own_envelope(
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
        ]

        async def receive():
            return next(incoming)

        async def send(message):
            sent.append(message)

        async def downstream(scope, replay, send):
            received.extend([await replay(), await replay()])
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": list(original),
                }
            )

        app = WebBoundary(downstream, SETTINGS, EdgeIdentity())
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
        headers = sent[0]["headers"]
        self.assertEqual(headers[:2], original)
        self.assertEqual(
            [value for name, value in headers if name == b"cache-control"],
            [b"public", b"no-store"],
        )
        self.assertEqual(
            [
                value
                for name, value in headers
                if name == b"x-content-type-options"
            ],
            [b"fixture", b"nosniff"],
        )
        sent.clear()
        scope["headers"] = [(b"content-type", b"text/plain")]

        async def unread():
            self.fail("Body read before media-type rejection")

        await app(scope, unread, send)
        self.assertEqual(sent[0]["status"], 415)
        self.assertNotIn(b"x-content-type-options", dict(sent[0]["headers"]))
        self.assertEqual(
            json.loads(sent[1]["body"]), {"error": {"code": "json_required"}}
        )


class WebConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_turn_releases_session_and_its_place(self):
        store, upstream = Sessions(), FakeUpstream()
        entered, release = asyncio.Event(), asyncio.Event()
        original_turn = upstream.turn

        async def blocked_turn(
            payload, client=None, network=None, session=None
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

    def website(self, app):
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )
        self.addAsyncCleanup(client.aclose)
        return client

    async def turn(self, token, version=0, client=None, **headers):
        return await (client or self.client).post(
            "/api/turn",
            json={"query": "氣候", "version": version},
            headers={
                "Origin": ORIGIN,
                "Authorization": "Bearer " + token,
                **headers,
            },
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
        api.backend.pause_on = "scope"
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

    async def cache_burst(self, api, sessions, topics):
        api.backend.entered.clear()
        api.backend.release.clear()
        turns = asyncio.gather(
            *(
                cache_turn(api, scope, topic)
                for (_, scope), topic in zip(sessions, topics, strict=True)
            )
        )
        try:
            await asyncio.wait_for(api.backend.entered.wait(), 5)
            await asyncio.sleep(0.02)
        finally:
            api.backend.release.set()
            replies = await asyncio.wait_for(turns, 5)
        return replies

    def test_public_owner_sessions_share_one_key_per_process(self):
        alice, bob = "user:" + "a" * 64, "guest:" + "a" * 64

        def create(store, owner):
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
        stale = await self.turn(token, **{"X-Search-Turn": fresh})
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(stale.json()["error"]["code"], "session_changed")

    async def test_batch_lookup_requires_same_version_and_an_exact_match(self):
        token = self.store.create()
        winner = "b" * 32
        candidates = [f"0:{c * 32}" for c in "abcd"]
        saved = await self.turn(token, **{"X-Search-Turn": f"0:{winner}"})
        self.assertEqual(saved.status_code, 200, saved.text)

        async def lookup(ids):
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
            [*candidates, "0:" + "e" * 32],
            [candidates[0], "1:" + winner],
            [candidates[0], "v2:0:" + winner],
            [candidates[0], ""],
        ):
            response = await lookup(invalid)
            self.assertEqual(response.status_code, 422, response.text)
        response = await self.turn(
            token, **{"X-Search-Turn": ",".join(candidates)}
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(len(self.upstream.calls), 1)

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
            payload, client=None, network=None, session=None
        ):
            entered.set()
            await release.wait()
            return await original_turn(payload, client, network, session)

        self.upstream.turn = blocked_turn
        with patch("search.web.app.UPSTREAM_TURNS", 1):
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

    async def upstream_turn(self, handler, client, network=None, session=None):
        factory = httpx.AsyncClient
        with (
            patch("search.web.upstream.read_secret", return_value="1" * 64),
            patch(
                "search.web.upstream.httpx.AsyncClient",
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

            def handler(request):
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

        def unkeyed(request):
            seen.append(request.headers.get("x-depositar-client"))
            return httpx.Response(429)

        with self.assertRaises(UpstreamError):
            await self.upstream_turn(unkeyed, None)
        self.assertEqual([None], seen)

    async def test_upstream_sends_the_network_key_beside_the_client_key(self):
        seen = []
        session = ScoreSession("e" * 64, int(time.time() * 1000) + 60_000)

        def handler(request):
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


class WebBodyDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_body_cancels_receive_with_website_error(
        self,
    ):
        store, upstream = Sessions(), FakeUpstream()
        token = store.create()
        app = create_app(SETTINGS, upstream, store)
        original_wait = asyncio.wait_for

        async def shortened_wait(awaitable, timeout):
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
                        "search.http.body.asyncio.wait_for",
                        side_effect=shortened_wait,
                    ):
                        response = await client.request(
                            method,
                            path,
                            content=stalled_body(),
                            headers=headers,
                        )
                    self.assertEqual(response.status_code, 400)
                    if method != "HEAD":
                        self.assertEqual(
                            response.json()["error"]["code"], "invalid_request"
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

    def test_bff_does_not_serve_frontend_files_or_fallback_pages(self):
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
            self.client.get(
                "/api/access", headers={"X-Depositar-Access-Version": "2"}
            ).json(),
            {
                "mode": "private",
                "principal": {"kind": "private", "id": None},
                "can_search": True,
                "limits": {"turns": None, "window_seconds": None},
                "trace_policy": {
                    "available": False,
                    "notice_version": "search-trace-v2",
                    "retention_days": 7.0,
                },
            },
        )

    def test_previous_page_can_confirm_private_access(self):
        response = self.client.get("/api/access")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "mode": "private",
                "principal": {"kind": "private", "id": None},
                "can_search": True,
                "limits": {"turns": None, "window_seconds": None},
                "login_url": None,
                "logout_url": None,
                "trace_policy": {
                    "available": False,
                    "notice_version": "search-trace-v2",
                    "retention_days": 7.0,
                },
            },
        )

    def test_access_projects_only_unexpired_notices_without_changing_access(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            notice_root = root / site_notice.DIRECTORY
            settings = replace(SETTINGS, notice_root=notice_root)
            client = ASGITestClient(create_app(settings, FakeUpstream()))
            self.addCleanup(client.close)
            headers = {"X-Depositar-Access-Version": "3"}
            baseline = self.client.get("/api/access", headers=headers).json()

            def access(notice=None):
                response = client.get("/api/access", headers=headers)
                self.assertEqual(200, response.status_code)
                expected = (
                    baseline
                    if notice is None
                    else {
                        **baseline,
                        "site_notice": notice,
                    }
                )
                self.assertEqual(expected, response.json())

            with patch.object(
                site_notice, "datetime", wraps=datetime
            ) as clock:
                clock.now.return_value = datetime(
                    2030, 1, 15, 12, tzinfo=timezone.utc
                )
                access()
                options = SimpleNamespace(
                    notice_action="set",
                    start="2030-01-15T13:00:00Z",
                    end="2030-01-15T14:00:00Z",
                    kind="degraded",
                    text="搜尋回應可能較慢。",
                )
                notice = site_notice.command(root, options)["notice"]
                access(notice)
                clock.now.return_value = datetime(
                    2030, 1, 15, 14, tzinfo=timezone.utc
                )
                access()
                file = notice_root / site_notice.FILENAME
                file.write_bytes(b"{")
                access()
                options.notice_action = "clear"
                site_notice.command(root, options)
                access()

    def test_access_reloads_kubelet_projected_notice(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        projected = root / "projected"
        projected.mkdir()
        key = projected / site_notice.FILENAME
        data = projected / "..data"
        key.symlink_to(Path(data.name) / key.name)
        settings = replace(
            SETTINGS, notice_root=root, projected_notice_root=projected
        )
        client = ASGITestClient(create_app(settings, FakeUpstream()))
        self.addCleanup(client.close)

        def access():
            response = client.get(
                "/api/access", headers={"X-Depositar-Access-Version": "3"}
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["cache-control"])
            return response.json().get("site_notice")

        def project(generation, payload):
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
        clock.now.return_value = datetime(2030, 1, 15, 14, tzinfo=timezone.utc)
        self.assertIsNone(access())
        clock.now.return_value = datetime(2030, 1, 15, 12, tzinfo=timezone.utc)
        project("..three", b" " * site_notice.MAX_BYTES + b"{}")
        self.assertIsNone(access())
        project(
            "..four", json.dumps(notice | {"text": "<b>維護</b>"}).encode()
        )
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
    async def test_fixture_plans_keep_temporal_and_pending_refinements(self):
        from tests.support.web_fixture import Backend

        backend = Backend()
        cases = (
            ("氣候", "", None, {"time_op": "keep"}),
            (
                "找 2025 年的氣候資料",
                "",
                None,
                {"time_op": "set", "time": {"start": "2025", "end": "2025"}},
            ),
            ("附近的資料", "", None, {"action": "clarify", "topic": None}),
            ("2025年農曆正月初一", "", None, {"time_op": "lunar"}),
            ("農曆文化", "", None, {"topic": "農曆文化"}),
            ("最近三年", "", None, {"time_op": "relative", "topic": "氣候"}),
            ("最近三年", "氣候", None, {"action": "refine", "topic": None}),
            ("CSV", "氣候", None, {"formats": include("CSV")}),
            (
                "2024",
                "氣候",
                None,
                {"time_op": "set", "time": {"start": "2024", "end": "2024"}},
            ),
            ("取消時間", "氣候", None, {"time_op": "clear"}),
            ("古蹟", "", "澎湖", {"topic": "澎湖古蹟"}),
        )
        for query, topic, pending, expected in cases:
            with self.subTest(query=query, topic=topic, pending=pending):
                result = await backend.call(
                    "conversation_plan",
                    {
                        "query": query,
                        "state": {"topic": topic},
                        "pending": pending,
                    },
                    1,
                )
                self.assertEqual(
                    {key: result[key] for key in expected}, expected
                )
        self.assertEqual(
            await backend.call("scope", {"query": "Python"}, 1),
            {"decision": "out_of_scope"},
        )
        self.assertEqual(
            await backend.call("scope", {"query": "氣候"}, 1),
            {"decision": "search"},
        )
        self.assertEqual(
            await backend.call("ready", {}, 1),
            {"ready": True, "documents": 5, "reranker_ready": True},
        )
        self.assertEqual(backend.calls, [("ready", {}, 1)])


class ConfigurationTests(unittest.TestCase):
    def test_intranet_http_requires_explicit_mode_and_keeps_exact_origin(self):
        origin = "http://192.168.200.40:28082"
        with self.assertRaises(ValueError):
            replace(SETTINGS, origin=origin)
        settings = replace(
            SETTINGS, origin=origin, access_mode="intranet-http"
        )
        with ASGITestClient(
            create_app(settings, FakeUpstream(), Sessions())
        ) as client:
            self.assertEqual(
                client.post(
                    "/api/session", json={}, headers={"Origin": origin}
                ).status_code,
                200,
            )
            for other in (ORIGIN, "http://192.168.200.41:28082", origin + "/"):
                with self.subTest(origin=other):
                    self.assertEqual(
                        client.post(
                            "/api/session", json={}, headers={"Origin": other}
                        ).status_code,
                        403,
                    )

    def test_intranet_http_permits_only_rfc1918_and_canonical_dedicated_port(
        self,
    ):
        for host in (
            "10.0.0.1",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.200.40",
        ):
            with self.subTest(host=host):
                replace(
                    SETTINGS,
                    origin=f"http://{host}:28082",
                    access_mode="intranet-http",
                )
        for origin in (
            "http://8.8.8.8:28082",
            "http://100.64.0.1:28082",
            "http://127.0.0.1:28082",
            "http://169.254.1.1:28082",
            "http://172.15.255.255:28082",
            "http://172.32.0.1:28082",
            "http://192.168.200.40",
            "http://192.168.200.40:80",
            "http://192.168.200.40:1023",
            "http://192.168.200.40:65536",
            "http://192.168.200.40:028082",
            "http://192.168.200.040:28082",
            "http://depositarai.test:28082",
            "http://[fd00::1]:28082",
            "https://192.168.200.40:28082",
            "http://user:pass@192.168.200.40:28082",
            "http://@192.168.200.40:28082",
            "http://192.168.200.40:28082/",
            "http://192.168.200.40:28082?",
            "http://192.168.200.40:28082#",
            "http://192.168.200.40:28082\\evil",
            "http://192.168.200.40:28082\n",
            " http://192.168.200.40:28082",
        ):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                replace(SETTINGS, origin=origin, access_mode="intranet-http")
        for mode in ("", "intranet", "public", None):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                replace(SETTINGS, access_mode=mode)

    def test_intranet_http_mode_environment_does_not_relax_upstream_tls(self):
        with patch.dict(
            os.environ,
            {
                "WEB_ORIGIN": "http://192.168.200.40:28082",
                "WEB_ACCESS_MODE": "intranet-http",
                "WEB_UPSTREAM": "https://private-api.test",
            },
            clear=True,
        ):
            configured = WebSettings.from_environment()
            self.assertEqual(configured.access_mode, "intranet-http")
            os.environ["WEB_UPSTREAM"] = "http://192.168.200.1:8000"
            with self.assertRaises(ValueError):
                WebSettings.from_environment()
            os.environ["WEB_UPSTREAM"] = "https://private-api.test"
            del os.environ["WEB_ACCESS_MODE"]
            with self.assertRaises(ValueError):
                WebSettings.from_environment()

    def test_optional_upstream_ca_environment_and_https_boundary(self):
        with patch.dict(
            os.environ,
            {
                "WEB_ORIGIN": ORIGIN,
                "WEB_UPSTREAM": "https://private-api.test",
                "WEB_UPSTREAM_CA_FILE": "/run/certs/upstream-ca.pem",
            },
            clear=True,
        ):
            configured = WebSettings.from_environment()
            self.assertEqual(
                configured.upstream_ca_file, Path("/run/certs/upstream-ca.pem")
            )
            os.environ["WEB_UPSTREAM_CA_FILE"] = ""
            self.assertIsNone(WebSettings.from_environment().upstream_ca_file)
            del os.environ["WEB_UPSTREAM_CA_FILE"]
            self.assertIsNone(WebSettings.from_environment().upstream_ca_file)
        for upstream, ca in (
            ("https://private-api.test", Path("relative.pem")),
            ("http://conversation-api:8000", Path("/ca.pem")),
        ):
            with (
                self.subTest(upstream=upstream),
                self.assertRaises(ValueError),
            ):
                WebSettings(
                    ORIGIN, upstream, Path("/key"), upstream_ca_file=ca
                )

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
            timeout=10,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            "HTTP fixtures import independently\n", completed.stdout
        )

    def test_no_plaintext_remote_upstream_or_url_credentials(self):
        for peer in (
            "http://backend.example.test:8000",
            "https://user:pass@backend.example.test",
            "https://backend.example.test/path",
            "file:///etc/passwd",
        ):
            with self.assertRaises(ValueError):
                WebSettings(ORIGIN, peer, Path("/key"))

    def test_no_public_plaintext_website_origin(self):
        for origin in (
            "http://0.0.0.0:18081",
            "http://website.example",
            "https://site.test/path",
            "https://site.test?x=1",
        ):
            with self.assertRaises(ValueError):
                WebSettings(
                    origin, "http://conversation-api:8000", Path("/key")
                )


class TransportTests(unittest.TestCase):
    def search_response(self):
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            ConversationFixture(),
        )
        response = asyncio.run(
            engine.turn(TurnRequest(query="氣候"), "bff-transport-test")
        )
        self.assertEqual(response.status, "ok")
        self.assertTrue(response.search.cards)
        return response.model_dump()

    def invoke(self, handler):
        factory = httpx.AsyncClient
        with (
            patch("search.web.upstream.read_secret", return_value="1" * 64),
            patch(
                "search.web.upstream.httpx.AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=httpx.MockTransport(handler), **kwargs
                ),
            ) as constructor,
        ):
            value = asyncio.run(Upstream(SETTINGS).turn({"query": "氣候"}))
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
        def handler(request):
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

    def test_current_search_response_passes_the_bff_boundary(self):
        value = self.search_response()
        self.assertTrue(
            {"answer", "planning_status", "clarification"}.isdisjoint(
                value["search"]
            )
        )
        result = self.invoke(lambda _request: httpx.Response(200, json=value))
        self.assertEqual(result.model_dump(), value)

    def test_new_client_accepts_a_legacy_plan_without_choice_metadata(self):
        value = self.search_response()
        value.update(
            status="clarification_required",
            reason="missing_topic",
            search=None,
            plan={
                **PLAN,
                "action": "clarify",
                "topic": None,
                "reason": "missing_topic",
            },
        )

        def legacy_api(request):
            self.assertEqual(
                "1", request.headers.get("X-Depositar-Clarification")
            )
            self.assertEqual({"query": "氣候"}, json.loads(request.content))
            return httpx.Response(200, json=value)

        result = self.invoke(legacy_api)
        self.assertEqual("clarification_required", result.status)
        self.assertIsNone(result.plan.clarification)

    def test_unapplied_wording_notices_reach_the_browser_reply(self):
        backend = ConversationFixture()
        backend.plan = {**PLAN, "topic": "除了台北市以外的河川監測"}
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
                "bff-notice-test",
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
                MESSAGES["value_not_answered"],
                "未套用的條件：英文。" + MESSAGES["language_unapplied"],
                "未套用的條件：排除台北市。"
                + MESSAGES["place_exclusion_unapplied"],
                "未套用的條件：偏好測站資料。"
                + MESSAGES["preference_unapplied"],
            ],
            browser.notices,
        )
        self.assertEqual("河川監測", browser.state.topic)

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

    def resource_context(self, dataset_url):
        return [
            {
                "resource_id": "11111111-1111-4111-8111-111111111111",
                "name": "氣候資料.csv",
                "format": "CSV",
                "url": dataset_url
                + "/resource/11111111-1111-4111-8111-111111111111",
                "columns": ["觀測日期", "氣溫"],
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

    def test_resource_context_passes_bff_without_rewriting_dataset_cards(self):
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
        cards = []
        for index in range(1, 21):
            dataset_url = prefix + "a" * (slug_chars - 2) + f"{index:02d}"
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

    def test_extreme_catalog_facets_fit_the_bff_with_all_twenty_cards(self):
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

    def test_compact_selected_facet_preserves_the_exact_bff_choice(self):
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

    def extreme_facet_response(self, selected, *, format_limit=9):
        backend = ConversationFixture()
        conditions = {"data_type": formats(exclude=[selected])}
        backend.plan.update(action="refine", topic=None)
        backend.retrieval = report("氣候", count=1, conditions=conditions)
        rows = backend.retrieval["results"]
        template = rows.pop()
        metadata = {}
        counts = {
            field: Counter()
            for field in ("publisher", "data_type", "language")
        }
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
                ConversationEngine,
                "catalog_values",
                return_value={
                    **{field: set(values) for field, values in counts.items()},
                    "data_type": {*counts["data_type"], selected},
                },
            ),
            patch(
                "search.api.shared.catalog.read_facet_metadata",
                return_value=metadata,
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

    def test_facets_preserve_each_card_that_fits_the_bff_without_facets(self):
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
            "search.api.shared.catalog.read_facet_metadata",
            return_value=metadata,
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
                    "name": "climate-2021.csv",
                    "description": "",
                    "url": "https://archive.example.test/climate-2021.csv",
                },
                {"name": "原始觀測紀錄", "description": ""},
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

            def retrieve(self, _query, _conditions, branch, _vector):
                if branch != "lexical":
                    raise AssertionError(
                        "vector lookup after embedding failure"
                    )
                return [(key, 1.0) for key in documents]

        class Worker(LocalBackend):
            def dispatch(self, operation, payload):
                return retrieval_index.search(payload, fixture.settings)

        class Backend(ConversationFixture):
            async def call(self, operation, payload, timeout):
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

    def test_maximum_catalog_labels_fit_worker_api_and_bff(self):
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
                "resources": [{"name": "無連結來源", "description": ""}] * 256
            }
            for key in documents
        }
        envelopes = []

        class Worker(LocalBackend):
            def dispatch(self, operation, payload):
                envelope = retrieval_index.search(payload, fixture.settings)
                envelopes.append(envelope)
                return envelope

        class Backend(ConversationFixture):
            async def call(self, operation, payload, timeout):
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
                "search.api.retrieval.pipeline.retrieve_with_embedding",
                return_value=(hits, branches, False),
            ),
            patch(
                "search.api.shared.catalog.read_facet_metadata",
                return_value=metadata,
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
            + sum(
                card_presentation_bytes(row["presentation"])
                for row in envelope["results"]
            ),
        )
        result = self.browser_budget_response(fixture, response)
        self.assertEqual("ok", result["status"])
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

    def browser_budget_response(self, fixture, response):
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
                "search.web.upstream.httpx.AsyncClient",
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
            + MAX_TURN_PRESENTATION_BYTES,
        )
        return reply.json()["result"]

    def extreme_facet_row(self, template, i):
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
            )
        }
        values["data_type"][0] = "潮位"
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

        def handler(request):
            calls.append(request)
            return httpx.Response(
                307, headers={"Location": "https://evil.test"}
            )

        with self.assertRaises(UpstreamError):
            self.invoke(handler)
        self.assertEqual(len(calls), 1)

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
        def handler(_request):
            raise httpx.ReadTimeout("internal secret")

        with self.assertRaises(UpstreamError) as caught:
            self.invoke(handler)
        self.assertNotIn("secret", str(caught.exception))

    def test_busy_and_inconsistent_status(self):
        with self.assertRaises(UpstreamError) as caught:
            self.invoke(lambda _request: httpx.Response(429))
        self.assertEqual(caught.exception.status, 429)
        value = TurnResponse(
            status="unavailable",
            message="暫停",
            state=SearchState(),
            revision="a" * 40,
        ).model_dump()
        with self.assertRaises(UpstreamError):
            self.invoke(lambda _request: httpx.Response(200, json=value))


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

        def openssl(*args):
            subprocess.run(
                ["openssl", *args],
                cwd=cls.root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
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
            def log_message(self, *_args):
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
