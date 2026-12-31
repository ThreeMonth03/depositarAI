"""Check consent, capacity and the capture allowance at public entry."""

import tempfile
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.trace.limits import TraceLimits
from depositarai.trace.store import TraceStore
from depositarai.trace.worker import TraceSink
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import (
    TRACE_VISITOR_WINDOW,
    SessionError,
)
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import ConversationHTTPFixture
from tests.support.private_files import private_text
from tests.support.web_support import BOB, SETTINGS, public_headers
from tests.trace.fixtures import NOTICE_VERSION
from tests.website_backend.overview.fixtures import (
    OverviewUpstream,
    ScoredFixture,
)

from .fixtures import (
    OPERATOR,
    PATIENT,
    AllowanceStoreFixture,
    EngineUpstream,
    TraceFixture,
)


class ConsentedWebsiteTests(TraceFixture):
    def public_client(
        self,
        *,
        configured=True,
        limits=PATIENT,
        upstream=None,
        store=None,
        operator=OPERATOR,
        sink=None,
    ):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = private_text(Path(temporary.name) / "edge-key", "d" * 64)
        notice_root = Path(temporary.name)
        store = store or AllowanceStoreFixture()
        root = notice_root / "traces"
        settings = replace(
            SETTINGS,
            trace_root=root if configured else None,
            trace_limits=limits,
            edge_secret_file=key,
            notice_root=notice_root,
            operator=operator,
            session_redis_host=(
                "fixture" if isinstance(store, AllowanceStoreFixture) else None
            ),
        )
        client = ASGITestClient(
            create_app(settings, upstream or self.upstream, store, sink)
        )
        self.addCleanup(client.close)
        return client, root

    def public_policy(self, client):
        access = client.get(
            "/api/access",
            headers={
                **public_headers(),
                "Accept": "application/json; depositar-access=3",
            },
        )
        self.assertEqual(access.status_code, 200)
        return access.json()["trace_policy"]

    def disclosure(self, client):
        """Return what the page says about sharing, without the other logs."""
        value = client.get("/trace-policy.json").json()
        del value["records"]
        return value

    def test_public_allowance_or_setup_failure_still_returns_search(self):
        store = AllowanceStoreFixture()
        client, _ = self.public_client(store=store, sink=self.sink)
        for target, method, error in (
            (
                store,
                "claim_trace_slot",
                SessionError(503, "capture_unavailable"),
            ),
            (self.sink, "reserve", OSError("fixture setup failed")),
        ):
            with (
                self.subTest(method=method),
                patch.object(target, method, side_effect=error),
            ):
                value, headers = self.session(client, headers=public_headers())
                self.assertFalse(value["trace"]["enabled"])
                self.assertEqual(
                    "unavailable", value["trace"]["capture_status"]
                )
                result = self.turn(client, headers)
                self.assertEqual(200, result.status_code, result.text)
                self.assertEqual("ok", result.json()["result"]["status"])
                self.assertEqual(
                    200,
                    client.delete("/api/session", headers=headers).status_code,
                )
        self.assertEqual({}, store.claims)
        self.assertEqual([], self.sink.events)
        self.assertEqual(set(), self.sink.reservations)
        accepted, _ = self.session(client, headers=public_headers())
        self.assertTrue(accepted["trace"]["enabled"])

    def test_a_refused_recording_counts_among_the_searches_of_a_network(self):
        store = AllowanceStoreFixture()
        store.network_capacity = 1
        client, _ = self.public_client(store=store, configured=False)
        refused, _ = self.session(client, headers=public_headers())
        self.assertFalse(refused["trace"]["enabled"])
        second = client.post(
            "/api/session", json={}, headers=public_headers(subject=BOB)
        )
        self.assertEqual(429, second.status_code, second.text)

    def test_a_record_has_time_for_the_last_question_of_a_search(self):
        client, _ = self.public_client(sink=self.sink)
        with patch.object(self.sink, "reserve", return_value="ready") as call:
            value, _ = self.session(client, headers=public_headers())
        _, expires = call.call_args.args
        self.assertGreater(expires - time.monotonic(), value["expires_in"])

    def test_consent_stays_when_the_writer_is_unavailable(self):
        client = self.start()
        with patch.object(self.sink, "status", side_effect=OSError):
            value, headers = self.session(client, headers=self.headers)
            trace = value["trace"]
            self.assertTrue(trace["enabled"])
            self.assertEqual("unavailable", trace["capture_status"])
            status = client.get("/api/session", headers=headers).json()
            self.assertEqual(trace, status["trace"])

    def test_public_capture_requires_persistent_allowance_store(self):
        self.assert_public_capture_off("unavailable", store=self.sessions)

    def test_public_capture_requires_an_operator_to_write_to(self):
        self.assert_public_capture_off(
            "deletion_contact_missing", operator=None
        )

    def assert_public_capture_off(self, reason, **options):
        client, root = self.public_client(**options)
        policy = self.public_policy(client)
        self.assertFalse(policy["available"])
        self.assertEqual(reason, policy["unavailable_reason"])
        # The disclosure can be read after losing the visitor identity.
        self.assertEqual(policy, self.disclosure(client))
        value, headers = self.session(client, headers=public_headers())
        self.assertFalse(value["trace"]["enabled"])
        self.assertEqual("unavailable", value["trace"]["capture_status"])
        reply = self.turn(client, headers)
        self.assertEqual(200, reply.status_code, reply.text)
        self.assertFalse(self.upstream.capture_replay)
        self.assertEqual([], list(root.glob("*/turn-*.json")))

    def test_restart_ends_a_shared_search_and_says_nothing_of_its_record(self):
        store = AllowanceStoreFixture()
        before, _ = self.public_client(store=store, sink=self.sink)
        value, headers = self.session(before, headers=public_headers())
        self.assertTrue(value["trace"]["enabled"])
        for sharing in (True, False):
            with self.subTest(sharing=sharing):
                after, _ = self.public_client(
                    store=store, sink=self.sink, configured=sharing
                )
                withdrawal = after.request(
                    "PATCH",
                    "/api/session",
                    json={"capture": False},
                    headers=headers,
                )
                self.assertEqual(410, withdrawal.status_code)
                reset = after.delete("/api/session", headers=headers)
                self.assertEqual(
                    {"status": "cleared", "trace": None}, reset.json()
                )

    def test_rejected_full_capture_pool_does_not_spend_network_allowance(self):
        client, _ = self.public_client(limits=TraceLimits(max_sessions=1))
        first, first_headers = self.session(client, headers=public_headers())
        self.assertTrue(first["trace"]["enabled"])
        second_network = {
            **public_headers(subject=BOB),
            "X-Depositar-Client-Network": "2001:db8:abcd::/48",
        }
        refused, headers = self.session(client, headers=second_network)
        self.assertFalse(refused["trace"]["enabled"])
        self.assertEqual("session_limit", refused["trace"]["capture_status"])
        turn = self.turn(client, headers)
        self.assertEqual(200, turn.status_code, turn.text)
        self.assertEqual(
            200,
            client.delete("/api/session", headers=first_headers).status_code,
        )
        accepted, _ = self.session(client, headers=second_network)
        self.assertTrue(accepted["trace"]["enabled"])

    def test_a_withdrawn_search_stays_until_its_record_is_deleted(self):
        client, _ = self.public_client(sink=self.sink)

        def record(network):
            return self.session(
                client,
                headers={
                    **public_headers(),
                    "X-Depositar-Client-Network": network,
                },
            )

        _, first = record("192.0.2.0/24")
        record("198.51.100.0/24")
        self.sink.deletion = "pending"
        client.request(
            "PATCH", "/api/session", json={"capture": False}, headers=first
        ).raise_for_status()
        for deletion in ("pending", "unavailable"):
            with self.subTest(deletion):
                self.sink.deletion = deletion
                status = client.get("/api/session", headers=first)
                self.assertEqual(200, status.status_code, status.text)
                self.assertEqual(
                    deletion, status.json()["trace"]["deletion_status"]
                )
                refused, _ = record("203.0.113.0/24")
                self.assertEqual(
                    "session_limit", refused["trace"]["capture_status"]
                )
        self.sink.deletion = "complete"
        status = client.get("/api/session", headers=first)
        self.assertEqual("complete", status.json()["trace"]["deletion_status"])
        accepted, _ = record("203.0.113.0/24")
        self.assertTrue(accepted["trace"]["enabled"])
        self.assertEqual(
            410, client.get("/api/session", headers=first).status_code
        )

    def test_full_writer_does_not_spend_network_allowance(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        limits = TraceLimits(max_sessions=1)
        store = AllowanceStoreFixture()
        sink = TraceSink(Path(temporary.name) / "traces", limits)
        client, _ = self.public_client(limits=limits, store=store, sink=sink)
        _, first_headers = self.session(client, headers=public_headers())
        self.assertEqual(200, self.turn(client, first_headers).status_code)
        self._wait_trace_status(
            client, first_headers, "capture_status", "captured"
        )
        client.request(
            "PATCH",
            "/api/session",
            headers=first_headers,
            json={"capture": False},
        ).raise_for_status()
        self._wait_trace_status(
            client, first_headers, "deletion_status", "complete"
        )
        client.delete("/api/session", headers=first_headers).raise_for_status()

        network = "2001:db8:abcd::/48"
        visitor = {
            **public_headers(subject=BOB),
            "X-Depositar-Client-Network": network,
        }
        refused, headers = self.session(client, headers=visitor)
        self.assertFalse(refused["trace"]["enabled"])
        self.assertEqual("session_limit", refused["trace"]["capture_status"])
        self.assertNotIn(network, store.claims)
        self.assertEqual(200, self.turn(client, headers).status_code)

        later = time.monotonic() + limits.ttl_seconds + 1
        with patch(
            "depositarai.trace.worker.time",
            SimpleNamespace(monotonic=lambda: later),
        ):
            sink._reap()
        accepted, headers = self.session(client, headers=visitor)
        self.assertTrue(accepted["trace"]["enabled"])
        self.assertEqual(200, self.turn(client, headers).status_code)
        self._wait_trace_status(client, headers, "capture_status", "captured")

    def test_public_notice_and_trace_require_consent(self):
        client, root = self.public_client()
        missing = client.post(
            "/api/session", headers=public_headers(), json={"capture": True}
        )
        self.assertEqual(422, missing.status_code)
        self.assertEqual(missing.json()["error"]["code"], "invalid_request")
        self.assertEqual(
            self.public_policy(client),
            {
                "available": True,
                # An old page sends this one, and this page the version of
                # its own words, if it is in the list.
                "consent_version": "search-trace-v3",
                "consent_versions": ["search-trace-v3", NOTICE_VERSION],
                "notice_version": "search-trace-v3",
                "notice_versions": ["search-trace-v3", NOTICE_VERSION],
                "retention_days": 7.0,
                "operator": {
                    "name": OPERATOR.name,
                    "email": OPERATOR.email,
                },
                "deletion_contact": OPERATOR.email,
            },
        )
        self.assertEqual(self.public_policy(client), self.disclosure(client))
        _, headers = self.session(
            client, capture=False, headers=public_headers()
        )
        query = "找沿岸潮位觀測資料"
        response = self.turn(client, headers, query=query)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["trace"]["enabled"])
        self.assertFalse(self.upstream.capture_replay)
        self.assertEqual(list(root.glob("*/turn-*.json")), [])
        value, headers = self.session(client, headers=public_headers())
        identifier = value["trace"]["shared_search_id"]
        self.assertRegex(identifier, r"^[0-9a-f]{32}$")
        self.assertNotEqual(identifier, value["token"])
        response = self.turn(client, headers, query="尋找海岸水位資料")
        self.assertEqual(response.status_code, 200, response.text)
        self._wait_trace_status(client, headers, "capture_status", "captured")
        path = root / identifier / "turn-001.json"
        self.assertEqual(list(root.glob("*/turn-*.json")), [path])
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(query, path.read_text())
        response = client.request(
            "PATCH", "/api/session", headers=headers, json={"capture": False}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self._wait_trace_status(client, headers, "deletion_status", "complete")
        self.assertFalse(path.exists())

    def test_public_capture_requires_configured_directory(self):
        self.assert_public_capture_off("unavailable", configured=False)

    def test_public_admission_is_shared_with_a_recorded_session(self):
        found = ConversationHTTPFixture(self, ScoredFixture()).turn()
        upstream = OverviewUpstream(TurnResponse.model_validate(found.json()))
        client, _ = self.public_client(sink=self.sink, upstream=upstream)
        for capture in (False, True):
            value, headers = self.session(
                client, capture=capture, headers=public_headers()
            )
            self.assertEqual(capture, value["trace"]["enabled"])
            self.turn(client, headers).raise_for_status()
            reply = client.post(
                "/api/overview", json={"version": 1}, headers=headers
            )
            self.assertEqual(200, reply.status_code, reply.text)

        first, recorded = upstream.clients
        self.assertEqual(first, recorded)
        self.assertIsNotNone(first)
        network, recorded_network = upstream.networks
        self.assertEqual(network, recorded_network)
        self.assertIsNotNone(network)
        self.assertEqual(
            [(first, network)] * 2,
            [(sent["client"], sent["network"]) for sent in upstream.options],
        )
        first_cache, recorded_cache = upstream.session_keys
        self.assertNotEqual(first_cache, recorded_cache)

    def test_recorded_sessions_stay_out_of_the_allowance_store(self):
        store = AllowanceStoreFixture()
        self.sessions = store
        client = self.start()
        value, headers = self.session(client)
        self.assertNotIn(value["token"], store.items)
        self.turn(client, headers).raise_for_status()
        self.assertEqual(len(self.sink.events), 1)

    def test_public_capture_limit_survives_new_identity_and_session_reset(
        self,
    ):
        starting = time.monotonic()
        store = AllowanceStoreFixture()
        store.clock = lambda: starting
        client, root = self.public_client(store=store)
        value, headers = self.session(client, headers=public_headers())
        self.assertTrue(value["trace"]["enabled"])
        response = client.delete("/api/session", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)

        other_visitor = public_headers(subject=BOB)
        # An old page refuses a reply with a version that it doesn't know.
        value = client.post(
            "/api/session",
            json={"capture": True, "notice_version": "search-trace-v3"},
            headers=other_visitor,
        ).json()
        self.assertEqual("search-trace-v3", value["trace"]["consent_version"])
        self.assertEqual("visitor_limit", value["trace"]["capture_status"])
        value, headers = self.session(client, headers=other_visitor)
        self.assertEqual(
            value["trace"],
            {
                "enabled": False,
                "shared_search_id": None,
                "test_session_id": None,
                "consent_version": NOTICE_VERSION,
                "notice_version": NOTICE_VERSION,
                "retention_days": 7.0,
                "capture_status": "network_limit",
                "deletion_status": "none",
            },
        )
        response = self.turn(client, headers, query="查找潮汐測站資料")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["result"]["status"], "ok")
        self.assertFalse(self.upstream.capture_replay)
        self.assertEqual(list(root.glob("*/turn-*.json")), [])

        other_network = {
            **other_visitor,
            "X-Depositar-Client-Network": "2001:db8:abcd::/48",
        }
        value, _ = self.session(client, headers=other_network)
        self.assertTrue(value["trace"]["enabled"])
        store.clock = lambda: starting + TRACE_VISITOR_WINDOW
        value, _ = self.session(client, headers=other_visitor)
        self.assertTrue(value["trace"]["enabled"])

    def test_public_capture_total_budget_preserves_search_results(self):
        # Leave room for the manifest and its gap, but not the turn payload.
        limits = replace(PATIENT, max_total_bytes=1024)
        upstream = EngineUpstream()
        upstream.roles = {"今年": "include"}
        client, root = self.public_client(limits=limits, upstream=upstream)
        value, headers = self.session(client, headers=public_headers())
        response = self.turn(client, headers, query="找今年的氣象觀測資料")
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["search"]["cards"])
        self._wait_trace_status(
            client, headers, "capture_status", "total_limit"
        )
        client.close()
        record = TraceStore(root, limits).export(
            value["trace"]["shared_search_id"]
        )
        self.assertEqual(record["events"], [])
        self.assertEqual(
            record["manifest"]["gaps"], [{"turn": 1, "status": "total_limit"}]
        )
