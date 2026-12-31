"""Check which private messages and fields are kept out of the record."""

import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.trace.store import TraceStore
from depositarai.website_backend.app import create_app
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import IDS, ConversationHTTPFixture
from tests.support.web_support import FakeUpstream
from tests.website_backend.overview.fixtures import (
    OverviewUpstream,
    ScoredFixture,
)

from .fixtures import EngineUpstream, TraceFixture


class ConsentedWebsiteTests(TraceFixture):
    def test_real_writer_round_trip_keeps_default_payload_absent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "traces"
            settings = replace(
                self.settings,
                trace_root=root,
                session_redis_host="session-redis",
                session_redis_password_file=Path("/unused-session-password"),
            )
            upstream = EngineUpstream()
            upstream.roles = {}
            client = ASGITestClient(
                create_app(settings, upstream, self.sessions)
            )
            self.addCleanup(client.close)
            _, default_headers = self.session(client, capture=False)
            self.turn(client, default_headers, query="unconsented sentinel")
            client.close()
            client = ASGITestClient(
                create_app(settings, EngineUpstream(), self.sessions)
            )
            self.addCleanup(client.close)
            value, headers = self.session(client)
            self.assertNotIn(value["token"], self.sessions.items)
            self.turn(client, headers)
            self.turn(client, headers, version=1, query="改2023年")
            self._wait_trace_status(
                client, headers, "capture_status", "captured"
            )
            identifier = value["trace"]["shared_search_id"]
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

    def test_a_private_message_leaves_no_trace(self):
        client = self.start()
        value, headers = self.session(client)
        self.turn(client, headers, query="河川水質")
        session = self.sessions.get(value["token"])
        session.overview = OverviewRequest(
            query="河川水質",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:1],
        )
        link = session.overview_trace = (1, 0, "a" * 32)
        self.upstream.status, self.upstream.reason = "rejected", "distress"
        self.upstream.log_without_question = True
        reply = self.turn(client, headers, version=1, query="測試私人訊息")
        self.assertEqual(200, reply.status_code)
        self.assertNotIn("log_without_question", reply.json()["result"])
        # The summary on offer still belongs to the record of its search.
        self.assertEqual(link, session.overview_trace)
        self.upstream.status, self.upstream.reason = "ok", "none"
        self.upstream.log_without_question = False
        self.turn(client, headers, version=1, query="地下水位")
        self.assertEqual([1, 2], [event["turn"] for event in self.sink.events])
        self.assertEqual([], self.sink.gaps)
        # The evaluator compares these two numbers.
        self.assertEqual(
            [1, 2], [event["output"]["version"] for event in self.sink.events]
        )
        self.assertNotIn(
            "測試私人訊息", json.dumps(self.sink.events, ensure_ascii=False)
        )

    def test_no_record_follows_a_search_that_nobody_judged(self):
        client = self.start()
        _, headers = self.session(client)
        self.turn(client, headers, query="河川水質")
        self.upstream.log_without_question = True
        for status in ("ok", "degraded"):
            self.upstream.status = status
            version = 1 if status == "ok" else 2
            reply = self.turn(
                client, headers, version=version, query="測試私人訊息"
            ).json()
            self.assertEqual("unavailable", reply["trace"]["capture_status"])
            # The visitor can still delete the earlier record.
            self.assertTrue(reply["trace"]["enabled"])
        self.upstream.status, self.upstream.log_without_question = "ok", False
        self.turn(client, headers, version=3, query="只要 PDF")
        self.assertEqual([1], [event["turn"] for event in self.sink.events])
        self.assertEqual([], self.sink.gaps)

    def test_a_record_that_failed_to_start_stops_with_its_search(self):
        client = self.start()
        _, headers = self.session(client)
        self.upstream.log_without_question = True
        with patch(
            "depositarai.website_backend.trace.SearchTrace.begin",
            side_effect=RuntimeError,
        ):
            self.turn(client, headers, query="測試私人訊息").raise_for_status()
        self.upstream.log_without_question = False
        self.turn(
            client, headers, version=1, query="只要 PDF"
        ).raise_for_status()
        self.assertEqual([], self.sink.events)

    def test_a_private_turn_stops_an_inflight_overview_record(self):
        found = ConversationHTTPFixture(self, ScoredFixture()).turn()
        upstream = OverviewUpstream(TurnResponse.model_validate(found.json()))
        client = self.start(upstream)
        _, headers = self.session(client)
        self.turn(client, headers).raise_for_status()

        async def during_summary(*args, **kwargs):
            upstream.result = upstream.result.model_copy(
                update={"log_without_question": True}
            )
            private = await asyncio.to_thread(
                self.turn, client, headers, version=1
            )
            private.raise_for_status()
            return upstream.sentences

        with (
            patch.object(upstream, "overview", during_summary),
            patch.object(self.sink, "enqueue_overview", create=True) as write,
        ):
            reply = client.post(
                "/api/overview", json={"version": 1}, headers=headers
            )
        self.assertEqual(200, reply.status_code, reply.text)
        write.assert_not_called()
        self.assertEqual(1, len(self.sink.events))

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
        self.assertEqual(1, len(self.sink.events))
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
