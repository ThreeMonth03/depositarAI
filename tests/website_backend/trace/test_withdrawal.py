"""Check which records and earlier searches survive a withdrawal."""

import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.wire.turn_plan import CatalogTurnPlan
from depositarai.api.conversation.wire.types import CountSelection, SearchState
from depositarai.http_server.app_events import AppEventSink
from depositarai.website_backend.sessions import (
    SessionError,
    Sessions,
    encode_session,
)
from depositarai.website_backend.trace import SearchTrace

from .fixtures import (
    AllowanceStoreFixture,
    EngineUpstream,
    GatedUpstream,
    TraceFixture,
)


class ConsentedWebsiteTests(TraceFixture):
    def test_withdrawal_during_an_earlier_question_removes_the_link(self):
        trace = SearchTrace(self.settings, self.sink)
        session = self.sessions.get(self.sessions.create(capture=True))
        for topic in ("Rain", "Wind"):
            session.state = SearchState(topic=topic)
            session.advance_turn()
            session.remember_search()

        def earlier(payload):
            self.assertEqual(["Rain"], payload["earlier_topics"])
            trace.withdraw(session)
            return {
                "reason": "earlier_search",
                "plan": CatalogTurnPlan(
                    action="ask_about_earlier_search",
                    earlier_search=1,
                    record_rank=None,
                ),
            }

        data = self.answer_with(trace, session, earlier)
        self.assertEqual(3, data["version"])
        self.assertEqual((), session.history)
        self.assertNotIn("earlier_search_version", data["result"])
        self.assertEqual([], self.sink.events)

    def test_a_withdrawn_search_keeps_no_count(self):
        counted = {
            "reason": "catalog_count",
            "count_selection": CountSelection(
                scope=SearchState(topic="Rain"),
                forms=["rain"],
                reference=False,
                quoted=[],
                basis="Rain",
                lang=0,
            ),
        }
        for during in (False, True):
            with self.subTest(during=during):
                trace = SearchTrace(self.settings, self.sink)
                session = self.sessions.get(self.sessions.create(capture=True))

                def count(_payload, session=session, trace=trace):
                    if during:
                        trace.withdraw(session)
                    return counted

                data = self.answer_with(trace, session, count)
                self.assertEqual(
                    None if during else 1, data["result"].get("count_version")
                )
                trace.withdraw(session)
                self.assertNotIn("Rain", encode_session(session).decode())
                with self.assertRaises(SessionError) as refused:
                    session.saved_search(1)
                self.assertEqual(
                    "earlier_search_unavailable", refused.exception.code
                )

    def test_withdrawal_leaves_the_ordinary_summary_record(self):
        # With shared sessions, a recorded search has a store of its own.
        for sessions in (Sessions(), AllowanceStoreFixture()):
            with self.subTest(store=type(sessions).__name__):
                self.check_summary_record(sessions)

    def check_summary_record(self, sessions):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(
                Path(temporary), sessions=sessions
            )
            with (
                patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ),
                patch.object(AppEventSink, "submit", autospec=True) as submit,
            ):
                session, headers = self.session(client)
                self.assertEqual(
                    not sessions.has_persistent_trace_allowances,
                    session["token"] in sessions.items,
                )
                self.assertEqual(200, self.turn(client, headers).status_code)
                reply = client.request(
                    "PATCH",
                    "/api/session",
                    json={"capture": False},
                    headers=headers,
                )
                self.assertEqual(200, reply.status_code)
                self._wait_trace_status(
                    client, headers, "deletion_status", "complete"
                )
                summary = client.post(
                    "/api/overview", json={"version": 1}, headers=headers
                )
                self.assertEqual(200, summary.status_code)
            client.close()
            turn, event = [
                call.args[1].fields(False)
                for call in submit.call_args_list
                if call.args[0].source == "bff"
            ]
            self.assertEqual("turn", turn["event"])
            self.assertEqual("overview", event["event"])
            self.assertEqual("shown", event["outcome"])
            for field in ("session_id", "turn_version"):
                self.assertEqual(turn[field], event[field])
            self.assertNotEqual(turn["request_id"], event["request_id"])

    def test_withdraw_deletes_the_saved_searches(self):
        client = self.start(EngineUpstream())
        value, headers = self.session(client)
        self.turn(client, headers)
        session = self.sessions.get(value["token"])
        self.assertEqual(1, len(session.history))
        reply = client.request(
            "PATCH", "/api/session", json={"capture": False}, headers=headers
        )
        self.assertEqual(200, reply.status_code)
        self.assertEqual((), session.history)
        self.assertNotIn(
            "resume", client.get("/api/session", headers=headers).json()
        )
        response = client.post(
            "/api/turn",
            headers=headers,
            json={"version": 1, "edit": {"op": "restore", "version": 1}},
        )
        self.assertEqual(
            "earlier_search_unavailable", response.json()["error"]["code"]
        )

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

    def test_origin_and_token_cannot_be_replaced_by_test_identifier(self):
        client = self.start()
        value, headers = self.session(client)
        for change, status in (
            ({"Origin": "https://evil.example"}, 403),
            (
                {
                    "Authorization": "Bearer "
                    + value["trace"]["shared_search_id"]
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
        self.assertTrue(self.sessions.get(value["token"]).capture_enabled)
        self.assertEqual(self.sink.revoked, {})
