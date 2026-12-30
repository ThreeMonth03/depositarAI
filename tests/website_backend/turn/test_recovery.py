"""Check recovery of a committed turn against current eligibility."""

import asyncio
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from depositarai import eligibility
from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.shared.config import Settings
from depositarai.website_backend.upstream import Upstream, UpstreamError
from tests.api.conversation.fixtures.records import about_dataset
from tests.support.dataset_fixtures import (
    ConversationFixture,
    ConversationHTTPFixture,
)
from tests.support.described_datasets import (
    COMPLETE,
    RECORDS,
    DescribedDatasets,
)
from tests.support.web_support import SETTINGS

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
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

    def test_two_attempts_share_a_lookup_only_at_the_same_version(self):
        self.turn()
        for second, status in (("1:", 204), ("2:", 422), ("v2:1:", 422)):
            pair = f"1:{'a' * 32},{second}{'b' * 32}"
            with self.subTest(second=second):
                lookup = self.client.get(
                    "/api/session",
                    headers={**self.headers, "X-Search-Turn": pair},
                )
                self.assertEqual(status, lookup.status_code)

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

    def use_api(self, settings: Settings, backend: ConversationFixture):
        """Send turns and checks to the API, with a list of its own."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        listing = root / eligibility.FILE_NAME
        listing.write_bytes(eligibility.encode(0, {}))
        settings = replace(settings, eligibility_root=root)
        upstream = Upstream(replace(SETTINGS, key_file=settings.key_file))
        self.upstream.turn = upstream.turn
        self.upstream.eligible = upstream.eligible
        transport = httpx.ASGITransport(app=create_api(settings, backend))
        factory = httpx.AsyncClient
        client = patch(
            "depositarai.website_backend.upstream.httpx.AsyncClient",
            side_effect=lambda **kwargs: factory(
                transport=transport, **kwargs
            ),
        )
        client.start()
        self.addCleanup(client.stop)
        return listing

    def withdraw(self, listing: Path, dataset_id: str):
        entry = {"evidence": "manual", "observed_at": "2026-12-05T12:00:00Z"}
        listing.write_bytes(eligibility.encode(1, {dataset_id: entry}))

    def test_recovery_checks_the_current_api_eligibility(self):
        api = ConversationHTTPFixture(self)
        listing = self.use_api(api.settings, api.backend)
        self.headers["X-Search-Turn"] = "0:" + "a" * 32
        saved = self.turn()
        self.assertEqual(200, saved.status_code, saved.text)
        cards = saved.json()["result"]["search"]["cards"]
        recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(saved.json(), recovered.json())

        everything = listing.read_bytes()
        self.withdraw(listing, cards[-1]["dataset_id"])
        self.assert_recovered_version_only()
        # Without the list, nobody can tell. The reply waits for it.
        listing.unlink()
        self.assert_recovery_is_busy()
        listing.write_bytes(everything)
        recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(saved.json(), recovered.json())

    def test_a_refusal_that_names_a_withdrawn_dataset_is_gone(self):
        catalog = DescribedDatasets([{**RECORDS[0], "organization": None}], {})
        self.addCleanup(catalog.close)
        backend = ConversationFixture()
        question = "Who published it and what was the average temperature?"
        backend.plan = about_dataset(question)
        backend.catalog_answer |= {
            "dataset": ["publisher"],
            "status": "needs_file_contents",
        }
        key_file = ConversationHTTPFixture(self).key_file
        listing = self.use_api(
            replace(catalog.settings, key_file=key_file), backend
        )
        self.store.get(self.token).previous_dataset_ids = (COMPLETE,)
        self.headers["X-Search-Turn"] = "0:" + "a" * 32
        saved = self.turn(query=question)
        self.assertEqual(200, saved.status_code, saved.text)
        result = saved.json()["result"]
        self.assertEqual("rejected", result["status"])
        self.assertIn("範例灣水質監測", result["message"]["text"])
        self.assertIn("Organization — Not given", result["message"]["text"])
        recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(saved.json(), recovered.json())
        self.withdraw(listing, COMPLETE)
        self.assert_recovered_version_only()

    def test_a_kept_reply_waits_until_the_api_can_check_it(self):
        self.use_conversation_engine()
        self.headers["X-Search-Turn"] = "v2:0:" + "a" * 32
        saved = self.turn().raise_for_status()
        with patch.object(
            self.upstream, "eligible", side_effect=UpstreamError
        ):
            self.assert_recovery_is_busy()
        recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(saved.json(), recovered.json())

    def assert_recovery_is_busy(self):
        lookup = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(429, lookup.status_code, lookup.text)
        self.assertEqual("busy", lookup.json()["error"]["code"])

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
