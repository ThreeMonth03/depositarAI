"""Check which attempts can be retried or looked up after a busy reply."""

import asyncio
from collections.abc import Sequence
from typing import Any
from unittest.mock import patch

from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.website_backend.app import create_app
from depositarai.website_backend.upstream import UpstreamError
from tests.support.web_support import ORIGIN, SETTINGS

from .fixtures import AdmissionFixture


class WebAdmissionTests(AdmissionFixture):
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
