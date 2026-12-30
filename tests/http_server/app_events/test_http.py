"""Check event records across the website and private API."""

import os
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from depositarai.api.shared.backend import BackendFailure
from depositarai.http_server.app_events import (
    AppEventSink,
)
from depositarai.http_server.request_audit import (
    correlation_headers,
)
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.upstream import Upstream
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    KEY,
    ConversationHTTPFixture,
    report,
)
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream

from .fixtures import QUESTION, records


class FixtureUpstream(Upstream):
    """Send website server calls and their IDs through the private API."""

    def __init__(self, settings, api):
        super().__init__(settings)
        self.api = api

    async def _version(self):
        response = self.api.get(
            "/v1/version", headers={"Authorization": "Bearer " + KEY}
        )
        return response.raise_for_status().json()

    async def _post(
        self, path, payload, model, _limit, _deadline, *, admission=None
    ):
        response = self.api.post(
            path,
            json=payload,
            headers={
                **(admission or {}),
                **correlation_headers(),
                "Authorization": "Bearer " + KEY,
            },
        )
        return model.model_validate_json(response.raise_for_status().content)


class EventHTTPTests(unittest.TestCase):
    def test_oversize_before_django(self):
        import asyncio

        import httpx

        async def post():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://testserver",
            ) as client:
                return await client.post(
                    "/api/turn",
                    headers={"Origin": ORIGIN},
                    json={"query": "private" * 1000},
                )

        sink = AppEventSink("bff", keep_raw=True)
        with patch(
            "depositarai.website_backend.app.configured_events",
            return_value=sink,
        ):
            app = create_app(SETTINGS, FakeUpstream())
            reply = asyncio.run(post())
            self.assertEqual(reply.status_code, 413)
            _, event = sink.queue.get_nowait()
            row = event.fields(True)
            self.assertEqual(row["request_id"], reply.headers["X-Request-ID"])
            self.assertEqual(row["reason"], "body_limit")
            self.assertNotIn("private", str(row))

    def test_refusals_have_a_reason_but_no_words_even_with_raw_logging(self):
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.dict(
                os.environ,
                {
                    "DEPOSITAR_APP_EVENTS": "1",
                    "DEPOSITAR_APP_EVENTS_RAW_TEXT": "1",
                },
            ),
        ):
            api = ConversationHTTPFixture(self)
            settings = replace(SETTINGS, key_file=api.key_file)
            expected = []
            with ASGITestClient(
                create_app(settings, FakeUpstream())
            ) as website:
                for client, path, headers in (
                    (website, "/api/turn", {"Origin": ORIGIN}),
                    (api.client, "/v1/turn", api.headers),
                ):
                    for query, status, reason in (
                        ("private\u202e", 422, "query invisible characters"),
                        ("private" * 3000, 413, "body_limit"),
                    ):
                        reply = client.post(
                            path,
                            json={"query": query, "version": 0},
                            headers=headers,
                        )
                        self.assertEqual(reply.status_code, status)
                        expected.append(
                            (reply.headers["X-Request-ID"], reason)
                        )
                # Their conversation is gone, or never was.
                for token, fields, status, reason in (
                    ("x" * 43, {}, 410, "session_expired"),
                    ("", {}, 401, "session_required"),
                    ("x" * 43, {"timezone": "x"}, 422, "invalid_timezone"),
                ):
                    reply = website.post(
                        "/api/turn",
                        json={"query": "private", "version": 1, **fields},
                        headers={
                            "Origin": ORIGIN,
                            "Authorization": "Bearer " + token,
                        },
                    )
                    self.assertEqual(reply.status_code, status)
                    self.assertEqual(reply.json()["error"]["code"], reason)
                    expected.append((reply.headers["X-Request-ID"], reason))
            api.client.close()
        self.assertNotIn("private", output.getvalue())
        # The website and the API each write their own records.
        self.assertCountEqual(
            [(row["request_id"], row["reason"]) for row in records(output)],
            expected,
        )
        self.assertTrue(
            all(row["event"] == "turn_refused" for row in records(output))
        )

    def test_a_site_with_shared_searches_records_a_missing_session(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        settings = replace(SETTINGS, trace_root=Path(folder))
        # As with Redis, the shared searches then have a store of their own.
        sessions = Sessions()
        sessions.has_persistent_trace_allowances = True
        output = StringIO()
        with redirect_stdout(output):
            app = create_app(settings, FakeUpstream(), sessions)
            with ASGITestClient(app) as website:
                reply = website.post(
                    "/api/turn",
                    json={"query": "private", "version": 0},
                    headers={"Origin": ORIGIN},
                )
        self.assertEqual(401, reply.status_code)
        (row,) = records(output)
        self.assertEqual("turn_refused", row["event"])
        self.assertEqual("session_required", row["reason"])
        self.assertEqual(reply.headers["X-Request-ID"], row["request_id"])
        self.assertNotIn("private", output.getvalue())

    def exercise(self, enabled):
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.dict(
                os.environ,
                {
                    "DEPOSITAR_APP_EVENTS": enabled,
                    "DEPOSITAR_APP_EVENTS_RAW_TEXT": "0",
                },
            ),
        ):
            api = ConversationHTTPFixture(self)
            settings = replace(SETTINGS, key_file=api.key_file)
            with ASGITestClient(
                create_app(settings, FixtureUpstream(settings, api.client))
            ) as website:
                request_id, probe_request_id, session_token = self.interact(
                    website
                )
            api.client.close()
        self.assertNotIn(session_token, output.getvalue())
        return records(output), request_id, probe_request_id

    def interact(self, website):
        origin = {"Origin": ORIGIN}
        opened = website.post("/api/session", json={}, headers=origin)
        session_token = opened.json()["token"]
        headers = {**origin, "Authorization": "Bearer " + session_token}
        first = website.post(
            "/api/turn",
            json={"query": QUESTION, "version": 0},
            headers={**headers, "X-Search-Turn": "0:" + "e" * 32},
        ).raise_for_status()
        reply = first.json()
        card = {
            "dataset_id": reply["result"]["search"]["cards"][0]["dataset_id"],
            "rank": 1,
            "proof": reply["interaction"]["cards"][0],
        }
        recovery = website.get(
            "/api/session",
            headers={**headers, "X-Search-Turn": "0:" + "e" * 32},
        )
        self.assertEqual(recovery.json()["interaction"], reply["interaction"])

        def send(action, fields):
            return website.post(
                "/api/interactions",
                json={"action": action, "version": reply["version"], **fields},
                headers=headers,
            )

        probe = send(
            "smoke_route_probe", {"proof": reply["interaction"]["answer"]}
        )
        self.assertEqual(probe.status_code, 422)
        self.assertEqual(probe.json(), {"error": {"code": "invalid_request"}})
        website.post(
            "/api/turn",
            json={"query": "氣候資料", "version": 1},
            headers=headers,
        ).raise_for_status()

        self.check_feedback(send, card, reply["interaction"]["answer"])
        return (
            first.headers["X-Request-ID"],
            probe.headers["X-Request-ID"],
            session_token,
        )

    def check_feedback(self, send, card, proof):
        click = send("result_click", card)
        self.assertEqual(click.status_code, 204)
        self.assertEqual(click.content, b"")
        self.assertEqual(
            send("result_click", {**card, "rank": 2}).status_code, 422
        )
        for action, target in (
            ("not_relevant", card),
            ("not_relevant", card),
            ("helpful", {"proof": proof}),
            ("helpful", {"proof": proof}),
            ("not_helpful", {"proof": proof}),
            ("not_helpful", {"proof": proof}),
            ("result_click", card),
        ):
            self.assertEqual(send(action, target).status_code, 204)
        self.assertEqual(
            send("not_helpful", {"proof": card["proof"]}).status_code, 422
        )

    def test_website_turns_and_interactions_join_the_private_api(self):
        rows, request_id, probe_request_id = self.exercise("1")
        self.assertNotIn(probe_request_id, {row["request_id"] for row in rows})
        first = {
            row["source"]: row
            for row in rows
            if row["event"] == "turn" and row["request_id"] == request_id
        }
        self.assertEqual(set(first), {"api", "bff"})
        api, website = first["api"], first["bff"]
        self.assertEqual(api["session_id"], website["session_id"])
        self.assertEqual(api["dataset_ids"], website["dataset_ids"])
        self.assertEqual(website["question_analysis"], "  氣候資料  [EMAIL]  ")
        self.assertEqual(website["turn_version"], 1)
        interactions = [row for row in rows if row["event"] != "turn"]
        self.assertEqual(
            [row["action"] for row in interactions],
            [
                "result_click",
                "not_relevant",
                "helpful",
                "not_helpful",
                "result_click",
            ],
        )
        for row in interactions:
            self.assertEqual(row["source"], "bff")
            self.assertEqual(row["session_id"], website["session_id"])
            self.assertEqual(row["turn_version"], 1)
            self.assertNotEqual(row["request_id"], request_id)
        click, _, answer, replacement, _ = interactions
        self.assertEqual(click["dataset_id"], website["dataset_ids"][0])
        self.assertEqual(click["rank"], 1)
        self.assertIsNone(answer["dataset_id"])
        self.assertIsNone(answer["rank"])
        self.assertNotIn("previous_action", answer)
        self.assertEqual(replacement["previous_action"], "helpful")

    def test_both_turn_lines_tell_an_empty_list_from_a_failed_part(self):
        empty = report("氣候", count=0)
        for case, broken, warnings in (
            ("nothing found", {"retrieval": empty}, []),
            (
                "no search by meaning",
                {"retrieval": {**empty, "vector_fallback": True}},
                ["vector_recall_unavailable"],
            ),
            ("no reranker", {"fail": "rerank"}, ["rerank_unavailable"]),
            (
                "no translation",
                {"fail": "conversation_translate"},
                ["translation_unavailable"],
            ),
        ):
            with self.subTest(case):
                api, website = self.turn_lines("找氣候資料", **broken)
                self.assertEqual(
                    [warnings] * 2, [api["warnings"], website["warnings"]]
                )
                self.assertTrue(api["has_search"] and website["has_search"])
        for line in self.turn_lines("找氣候資料，不要宜蘭"):
            self.assertEqual(["place_exclusion_unapplied"], line["warnings"])

    def test_the_turn_line_of_the_api_says_where_a_search_stopped(self):
        plain = "BackendFailure"
        for broken, status, stage, cause in (
            ({"plan": BackendFailure("private")}, "degraded", None, plain),
            ({"fail": "retrieve"}, "error", "retrieval_unavailable", None),
        ):
            with self.subTest(broken):
                api, website = self.turn_lines("找氣候資料", **broken)
                self.assertEqual((stage, cause), (api["stage"], api["cause"]))
                self.assertEqual(status, website["status"])
                self.assertEqual({None}, {website["stage"], website["cause"]})

    def turn_lines(self, query, **broken):
        """Search once, and return the lines of the API and the website."""
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.dict(os.environ, {"DEPOSITAR_APP_EVENTS": "1"}),
        ):
            api = ConversationHTTPFixture(self)
            for name, value in broken.items():
                setattr(api.backend, name, value)
            settings = replace(SETTINGS, key_file=api.key_file)
            with ASGITestClient(
                create_app(settings, FixtureUpstream(settings, api.client))
            ) as website:
                origin = {"Origin": ORIGIN}
                opened = website.post("/api/session", json={}, headers=origin)
                token = opened.json()["token"]
                website.post(
                    "/api/turn",
                    json={"query": query, "version": 0},
                    headers={**origin, "Authorization": "Bearer " + token},
                )
            api.client.close()
        return sorted(records(output), key=lambda row: row["source"])

    def test_events_disabled_still_accepts_search_and_feedback(self):
        rows, _, _ = self.exercise("0")
        self.assertEqual(rows, [])
