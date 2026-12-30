"""Check which summaries and citation decisions can be replayed."""

import asyncio
import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

import httpx

from depositarai.eligibility import EligibilityError
from depositarai.http_server.app_events import AppEventSink
from depositarai.trace.contract import validate_event

from .fixtures import PRIVATE_DRAFT_VALUES, StageBackend, TraceFixture


class ConsentedWebsiteTests(TraceFixture):
    def test_replay_keeps_overview_selection_beyond_the_first_five_cards(self):
        backend = StageBackend()
        backend.shared_publisher_cards = 5
        backend.plan["roles"] = {"CSV": "include"}
        for query in ("Climate observations CSV", "氣候觀測 CSV"):
            with (
                self.subTest(query=query),
                tempfile.TemporaryDirectory() as temporary,
            ):
                client, bridge, store = self._stage_website(
                    Path(temporary), backend=backend
                )
                with patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ):
                    identifier, result, _ = self._turn_and_overview(
                        client, True, top_k=8, query=query
                    )
                client.close()
                (event,) = store.export(identifier)["events"]
                ids = [
                    card["dataset_id"] for card in result["search"]["cards"]
                ]
                selected = [ids[i] for i in (0, 1, 5, 6, 7)]
                self.assertEqual(selected, event["overview"]["dataset_ids"])
                self.assertEqual(event, validate_event(event))
                for invalid in (
                    selected[::-1],
                    [*selected[:-1], "00000000-0000-0000-0000-000000000099"],
                ):
                    event["overview"]["dataset_ids"] = invalid
                    with self.assertRaisesRegex(
                        ValueError, "trace_overview_datasets_invalid"
                    ):
                        validate_event(event)
                event["overview"]["dataset_ids"] = selected
                event["output"]["search"]["relevant_count"] = 7
                with self.assertRaisesRegex(
                    ValueError, "trace_overview_datasets_invalid"
                ):
                    validate_event(event)

    def test_search_ranking_and_overview_are_identical_with_consent(self):
        with tempfile.TemporaryDirectory() as temporary:
            backend = StageBackend()
            backend.plan["roles"] = {"2024": "include", "CSV": "include"}
            client, bridge, store = self._stage_website(
                Path(temporary), backend=backend
            )
            with (
                patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ),
                patch(
                    "depositarai.website_backend.turn.utc_now",
                    return_value="2026-12-07T00:00:00Z",
                ),
            ):
                disabled, plain, plain_overview = self._turn_and_overview(
                    client, False
                )
                self.assertIsNone(bridge.stage_reply)
                identifier, traced, traced_overview = self._turn_and_overview(
                    client, True
                )
            self.assertIsNone(disabled)
            self.assertEqual(
                [(None, None)] * 2 + [("1", "1")] * 2,
                bridge.sent_stage_headers,
            )
            self.assertEqual(plain, traced)
            self.assertEqual(plain_overview, traced_overview)
            self.assertEqual(
                [
                    {
                        "text": "〈氣溫觀測〉收錄逐日的氣溫（CSV）。",
                        "sources": [1],
                    }
                ],
                traced_overview["overview"]["sentences"],
            )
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
            event = export["events"][0]
            self._check_private_overview_export(
                store, identifier, bridge.stage_reply, event
            )
            self._check_observed_turn(event, expected)

    def _check_private_overview_export(self, store, identifier, wire, event):
        stored = (store.root / identifier / "turn-001.json").read_text()
        self.assertEqual(7, event["trace_version"])
        self.assertEqual(wire, event["overview"])
        self.assertEqual(event, json.loads(stored))
        for payload in (json.dumps(wire), stored, json.dumps(event)):
            for private in (*PRIVATE_DRAFT_VALUES, "2025550147", "raw_text"):
                self.assertNotIn(private, payload)

    def _check_observed_turn(self, event, expected):
        stages, overview = event["stages"], event["overview"]
        self.assertIsNotNone(stages)
        (measured,) = stages["model_calls"]["conversation_plan"]
        self.assertEqual({"model_http_ms"}, set(measured))
        self.assertGreaterEqual(measured["model_http_ms"], 0)
        for stage in ("Read", "Propose", "Check", "Commit"):
            self.assertEqual("executed", stages["status"][stage])
            self.assertIn(stage, stages["planning"])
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
        self.assertEqual(3, overview["input_count"])
        self.assertEqual(
            [True, False, False, False, False], overview["dataset_cited"]
        )
        self.assertEqual(
            [
                {"sources": [1], "decision": "kept"},
                {"sources": [2], "decision": "invalid_text"},
                {"sources": [None], "decision": "invalid_sources"},
            ],
            overview["candidates"],
        )

    def test_unrequested_stages_are_rejected_on_turn_and_overview(self):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, _ = self._stage_website(Path(temporary))
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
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

    def test_inconsistent_citation_results_are_unmeasured_in_trace(self):
        for field in ("bad_overview_citations", "wrong_overview_source"):
            with self.subTest(field=field):
                self.check_inconsistent_citation(field)

    def check_inconsistent_citation(self, field):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(Path(temporary))
            setattr(bridge, field, True)
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                identifier, _, overview = self._turn_and_overview(client, True)
            self.assertEqual("ok", overview["overview"]["status"])
            client.close()
            stage = store.export(identifier)["events"][0]["overview"]
            self.assertEqual("evidence_unavailable", stage["reason"])
            self.assertNotIn("dataset_cited", stage)

    def test_a_summary_that_failed_is_recorded_as_asked_for(self):
        """Without an update, the record says that nobody asked for one."""

        async def lose(_):
            raise httpx.ReadTimeout("")

        for is_lost, reason in (
            (False, "unavailable"),
            (True, "evidence_unavailable"),
        ):
            with (
                self.subTest(reason=reason),
                tempfile.TemporaryDirectory() as temporary,
            ):
                backend = StageBackend()
                backend.overview_unavailable = True
                client, bridge, store = self._stage_website(
                    Path(temporary), backend=backend
                )
                with patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ):
                    session, headers = self.session(client)
                    first = self.turn(client, headers)
                    self.assertEqual(200, first.status_code)
                    if is_lost:
                        bridge.request = lose
                    outcome = client.post(
                        "/api/overview", json={"version": 1}, headers=headers
                    )
                    self.assertEqual(503, outcome.status_code)
                client.close()
                (event,) = store.export(session["trace"]["shared_search_id"])[
                    "events"
                ]
                stage = event["overview"]
                self.assertEqual("unmeasured", stage["status"])
                self.assertEqual(reason, stage["reason"])

    def test_a_withdrawal_after_the_checks_keeps_a_consistent_trace(self):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(Path(temporary))
            with (
                patch(
                    "depositarai.website_backend.upstream.httpx.AsyncClient",
                    bridge.client,
                ),
                patch.object(AppEventSink, "submit") as submit,
                patch(
                    "depositarai.api.conversation.overview.reply.require_eligible",
                    side_effect=EligibilityError("withdrawn"),
                ),
            ):
                session, headers = self.session(client)
                self.assertEqual(200, self.turn(client, headers).status_code)
                outcome = client.post(
                    "/api/overview", json={"version": 1}, headers=headers
                )
                self.assertEqual(503, outcome.status_code)
                event = submit.call_args.args[0].fields(False)
                self.assertEqual("unavailable", event["outcome"])
                self.assertEqual(
                    {"kept": 1, "invalid_text": 1, "invalid_sources": 1},
                    event["sentence_counts"],
                )
            client.close()
            identifier = session["trace"]["shared_search_id"]
            stage = store.export(identifier)["events"][0]["overview"]
            self.assertEqual("unavailable", stage["reason"])
            self.assertEqual([False] * 5, stage["dataset_cited"])
            self.assertEqual(
                "no_confirmed_source", stage["candidates"][0]["decision"]
            )

    def test_overview_retry_cannot_replace_a_newer_turn_with_the_same_cards(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            client, bridge, store = self._stage_website(
                Path(temporary), max_turns=2
            )
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                session, headers = self.session(client)
                self._interleave_overviews(client, bridge, headers)
            client.close()
            turns = store.export(session["trace"]["shared_search_id"])[
                "events"
            ]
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
