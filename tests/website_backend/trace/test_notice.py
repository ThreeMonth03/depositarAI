"""Check which notice the visitor accepted and who can see trace status."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.http_server.app_events import TurnEvent
from depositarai.trace.contract import CaptureChoice
from depositarai.website_backend.app import _capture_problem
from depositarai.website_backend.boundary import problem
from depositarai.website_backend.sessions import Session
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.turn import send_turn_and_update_session
from depositarai.website_backend.upstream import Upstream
from tests.support.web_support import SETTINGS
from tests.trace.fixtures import NOTICE_VERSION

from .fixtures import TraceFixture


class ConsentedWebsiteTests(TraceFixture):
    def test_literal_site_hides_words_even_with_an_older_api(self):
        settings = replace(
            self.settings, features={"features": {"literal_search": True}}
        )
        trace = SearchTrace(settings, self.sink)
        event = TurnEvent("request", "session", "rain")
        upstream = AsyncMock(spec=Upstream)
        upstream.turn.side_effect = self.upstream.turn
        asyncio.run(
            send_turn_and_update_session(
                TurnRequest(query="rain"),
                Session(expires=1),
                upstream,
                trace,
                {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"},
                problem,
                event=event,
            )
        )
        fields = event.fields(keep_raw=True)
        self.assertEqual(fields["input_kind"], "text")
        self.assertIsNone(fields["question_raw"])
        self.assertIsNone(fields["question_analysis"])

    def test_literal_site_rejects_consent_and_old_capture(self):
        settings = replace(
            self.settings, features={"features": {"literal_search": True}}
        )
        choice = CaptureChoice(capture=True, consent_version=NOTICE_VERSION)
        for public in (False, True):
            error = _capture_problem(choice, settings, public=public)
            self.assertIsNotNone(error)
            self.assertEqual(
                error.data["error"]["code"], "capture_unavailable"
            )

        trace = SearchTrace(settings, self.sink)
        session = Session(expires=1, capture_enabled=True)
        data = {"context": {}, "query": "rain", "top_k": 5}
        self.assertIsNone(trace.begin(session, data))
        self.assertEqual(session.trace_attempt, 0)

    def test_notice_policy_precedes_choice_and_requires_new_session(self):
        client = self.start()
        policy = client.get(
            "/api/access",
            headers={**self.headers, "X-Depositar-Access-Version": "3"},
        ).json()
        self.assertEqual(
            policy["trace_policy"],
            {
                "available": True,
                # An old page sends this one, and this page the version of
                # its own words, if it is in the list.
                "consent_version": "search-trace-v3",
                "consent_versions": ["search-trace-v3", NOTICE_VERSION],
                "notice_version": "search-trace-v3",
                "notice_versions": ["search-trace-v3", NOTICE_VERSION],
                "retention_days": 7.0,
            },
        )
        self.assertEqual(self.sessions.items, {})
        for choice in (
            {"capture": True},
            {"capture": 1},
            {"capture": True, "consent_version": "old"},
            {
                "capture": True,
                "consent_version": NOTICE_VERSION,
                "notice_version": "search-trace-v3",
            },
            {"capture": True, "consent_version": "search-trace-v2"},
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
        self.assertNotEqual(fresh["token"], fresh["trace"]["shared_search_id"])
        self.assertEqual(self.sessions.get(fresh["token"]).state.topic, "")
        self.assertIsNone(default["trace"]["shared_search_id"])

    def test_a_record_names_the_version_that_the_person_read(self):
        client = self.start()
        for field, version in (
            ("notice_version", "search-trace-v3"),
            ("consent_version", NOTICE_VERSION),
        ):
            opened = client.post(
                "/api/session",
                json={"capture": True, field: version},
                headers=self.headers,
            ).json()
            self.assertEqual(version, opened["trace"]["consent_version"])
            self.assertEqual(version, opened["trace"]["notice_version"])
            self.assertEqual(
                opened["trace"]["shared_search_id"],
                opened["trace"]["test_session_id"],
            )
            headers = {
                **self.headers,
                "Authorization": "Bearer " + opened["token"],
            }
            reply = self.turn(client, headers).json()
            self.assertEqual(version, reply["trace"]["consent_version"])
            consent = self.sink.events[-1]["consent"]
            self.assertEqual(version, consent["consent_version"])

    def test_previous_browser_can_search_after_notice_changes(self):
        client = self.start()
        access = client.get(
            "/api/access",
            headers={**self.headers, "X-Depositar-Access-Version": "2"},
        )
        self.assertEqual(
            {
                "available": False,
                "consent_version": "search-trace-v2",
                "notice_version": "search-trace-v2",
                "retention_days": 7.0,
            },
            access.json()["trace_policy"],
        )
        session, headers = self.session(client, capture=False)
        turn = self.turn(client, headers)
        self.assertEqual(200, turn.status_code, turn.text)
        for trace in (session["trace"], turn.json()["trace"]):
            self.assertFalse(trace["enabled"])
            self.assertEqual("search-trace-v2", trace["consent_version"])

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
            json={"capture": True, "consent_version": NOTICE_VERSION},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            "capture_unavailable", response.json()["error"]["code"]
        )
        self.assertEqual(self.sessions.items, {})
        self.assertEqual(self.sink.events, [])
