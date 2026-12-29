"""Check admission, lease loss and competing attempts across workers."""

import asyncio

from depositarai.website_backend.upstream import UpstreamError
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)


class SharedSessionsTests(SharedSessionsFixture):
    async def test_concurrent_edits_recover_only_the_winning_attempt(self):
        token = await self.start(self.a)
        first = await self.turn(self.a, token, 0)
        condition_id = first.json()["condition_editor"]["ids"]["time"]
        winner, loser = "a" * 32, "b" * 32
        update = {
            "op": "update",
            "id": condition_id,
            "value": {"group": "time", "start_year": 2024, "end_year": 2024},
        }
        remove = {"op": "remove", "id": condition_id}
        self.upstream_a.entered.clear()
        self.upstream_a.resume.clear()
        task = asyncio.create_task(self.edit(self.a, token, update, winner))
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            busy = await self.edit(self.b, token, remove, loser)
            self.problem(busy, 429, "session_busy")
        finally:
            self.upstream_a.resume.set()
            saved = await task
        self.assertEqual(200, saved.status_code, saved.text)
        self.problem(
            await self.edit(self.b, token, update, winner),
            409,
            "session_changed",
        )
        self.problem(
            await self.edit(self.b, token, remove, loser),
            409,
            "session_changed",
        )
        self.problem(
            await self.edit(self.b, token, remove, loser, version=2),
            422,
            "invalid_condition_id",
        )
        recovered = await self.reconcile(token, 1, winner)
        self.assertEqual(saved.json(), recovered.json())
        self.problem(
            await self.reconcile(token, 1, loser), 409, "session_changed"
        )
        self.assertEqual(2, len(self.upstream_a.calls))
        self.assertEqual([], self.upstream_b.calls)

    async def test_failed_attempts_are_fenced_across_servers(self):
        token = await self.start(self.a)
        first, second, fresh = (digit * 32 for digit in "abc")
        key = self.store_a._key(token)
        absent = await self.reconcile(token, attempt=first)
        self.assertEqual(absent.status_code, 204)
        self.assertEqual(
            absent.headers["X-Search-Turn-Status"], "not_admitted"
        )
        self.upstream_a.error = UpstreamError(503)
        for attempt in (first, second):
            self.problem(
                await self.turn(
                    self.a, token, 0, attempt=attempt, protected=True
                ),
                503,
                "upstream_unavailable",
            )
        for attempt in (first, second):
            status = await self.reconcile(token, attempt=attempt)
            self.assertEqual(status.status_code, 200)
            self.assertEqual(status.json()["status"], "failed")
            repeated = await self.turn(
                self.b, token, 0, attempt=attempt, protected=True
            )
            self.problem(repeated, 409, "attempt_failed")
        self.assertEqual(len(self.upstream_a.calls), 2)
        self.assertEqual(self.upstream_b.calls, [])
        self.assertGreater(await self.store_b.redis.pttl(key + ":attempts"), 0)
        successful = await self.turn(
            self.b, token, 0, attempt=fresh, protected=True
        )
        self.assertEqual(successful.json()["version"], 1)
        self.assertIsNone(await self.store_a.redis.get(key + ":attempts"))

    async def test_reconcile_never_reports_an_inflight_turn_as_uncommitted(
        self,
    ):
        token = await self.start(self.a)
        attempt = "a" * 32
        self.upstream_a.error = UpstreamError(429, charged=True)
        self.upstream_a.resume.clear()
        task = asyncio.create_task(
            self.turn(self.a, token, 0, attempt=attempt, protected=True)
        )
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            response = await self.reconcile(token, attempt=attempt)
            self.problem(response, 429, "busy")
        finally:
            self.upstream_a.resume.set()
            response = await task
        self.problem(response, 429, "busy")
        self.assertEqual("1", response.headers["X-Depositar-Turn-Charged"])
        outcome = await self.reconcile(token, attempt=attempt)
        self.assertEqual("failed", outcome.json()["status"])
        duplicate = await self.turn(
            self.b, token, 0, attempt=attempt, protected=True
        )
        self.problem(duplicate, 409, "attempt_failed")
        self.assertEqual([], self.upstream_b.calls)

    async def test_same_turn_commits_once_and_stale_version_cannot_run(self):
        token = await self.start(self.a)
        self.upstream_a.resume.clear()
        task = asyncio.create_task(self.turn(self.a, token, 0))
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            duplicate = await self.turn(self.b, token, 0)
            self.problem(duplicate, 429, "session_busy")
        finally:
            self.upstream_a.resume.set()
            result = await task
        self.assertEqual(result.status_code, 200, result.text)
        stale = await self.turn(self.b, token, 0)
        self.problem(stale, 409, "session_changed")
        self.assertEqual(self.upstream_b.calls, [])

    async def test_upstream_busy_does_not_exhaust_turn_attempts(self):
        token = await self.start(self.a)
        self.upstream_a.error = UpstreamError(429, 1)
        for index in range(64):
            response = await self.turn(
                self.a, token, 0, attempt=f"{index:032x}", protected=True
            )
            self.problem(response, 429, "busy")

        response = await self.turn(
            self.b, token, 0, attempt=f"{64:032x}", protected=True
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["version"], 1)

    async def test_full_attempt_history_allows_a_single_manual_submission(
        self,
    ):
        token = await self.start(self.a)
        self.upstream_a.error = UpstreamError(503)
        for index in range(64):
            response = await self.turn(
                self.a, token, 0, attempt=f"{index:032x}", protected=True
            )
            self.problem(response, 503, "upstream_unavailable")

        fresh = f"{64:032x}"
        response = await self.turn(
            self.b, token, 0, attempt=fresh, protected=True
        )
        self.problem(response, 409, "attempt_capacity")
        for protected in (True, False):
            response = await self.turn(
                self.b, token, 0, attempt=f"{0:032x}", protected=protected
            )
            self.problem(response, 409, "attempt_failed")
        self.assertEqual(self.upstream_b.calls, [])

        saved = await self.turn(self.b, token, 0, attempt=fresh)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["version"], 1)
        stale = await self.turn(self.a, token, 0, attempt=fresh)
        self.problem(stale, 409, "session_changed")

    async def test_batch_lookup_reads_a_matching_commit_from_another_server(
        self,
    ):
        token = await self.start(self.a)
        winner = "b" * 32
        saved = await self.turn(self.a, token, 0, attempt=winner)
        self.assertEqual(saved.status_code, 200, saved.text)
        candidates = [f"0:{c * 32}" for c in "abcd"]
        response = await self.b.get(
            "/api/session",
            headers={
                **self.bearer(token),
                "X-Search-Turn": ",".join(candidates),
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), saved.json())
        self.assertEqual(self.upstream_b.calls, [])

    async def test_busy_attempt_release_preserves_other_admissions(self):
        token = await self.start(self.a)
        failed, refused = "a" * 32, "b" * 32
        self.upstream_a.error = UpstreamError(503)
        self.problem(
            await self.turn(self.a, token, 0, attempt=failed, protected=True),
            503,
            "upstream_unavailable",
        )
        self.upstream_a.error = UpstreamError(429, 1)
        self.problem(
            await self.turn(self.a, token, 0, attempt=refused, protected=True),
            429,
            "busy",
        )
        response = await self.reconcile(token, attempt=refused)
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(
            response.headers["X-Search-Turn-Status"], "not_admitted"
        )
        response = await self.reconcile(token, attempt=failed)
        self.assertEqual(response.json()["status"], "failed")

    async def test_busy_after_lease_loss_keeps_the_attempt_fenced(self):
        token = await self.start(self.a)
        attempt = "a" * 32
        self.upstream_a.error = UpstreamError(429, 1)
        self.upstream_a.resume.clear()
        task = asyncio.create_task(
            self.turn(self.a, token, 0, attempt=attempt, protected=True)
        )
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            key = self.store_a._key(token) + ":turn"
            self.assertEqual(await self.store_a.redis.delete(key), 1)
        finally:
            self.upstream_a.resume.set()
            response = await task
        self.problem(response, 429, "busy")
        outcome = await self.reconcile(token, attempt=attempt)
        self.assertEqual(outcome.json()["status"], "failed")

    async def test_reset_fences_an_inflight_turn(self):
        token = await self.start(self.a)
        self.upstream_a.resume.clear()
        task = asyncio.create_task(self.turn(self.a, token, 0))
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            clear = await self.b.delete(
                "/api/session", headers=self.bearer(token)
            )
            self.assertEqual(clear.status_code, 200, clear.text)
        finally:
            self.upstream_a.resume.set()
            result = await task
        self.problem(result, 410, "session_expired")
        self.problem(await self.turn(self.b, token, 0), 410, "session_expired")

    async def test_lost_lease_cannot_commit_over_a_new_claim(self):
        token = await self.start(self.a)
        attempt = "a" * 32
        self.upstream_a.resume.clear()
        self.upstream_b.resume.clear()
        task_a = asyncio.create_task(
            self.turn(self.a, token, 0, attempt=attempt, protected=True)
        )
        await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
        key = self.store_a._key(token) + ":turn"
        self.assertEqual(await self.store_a.redis.delete(key), 1)
        outcome = await self.reconcile(token, attempt=attempt)
        self.assertEqual(outcome.json()["status"], "failed")
        self.problem(
            await asyncio.wait_for(
                self.turn(self.b, token, 0, attempt=attempt, protected=True),
                5,
            ),
            409,
            "attempt_failed",
        )
        task_b = asyncio.create_task(self.turn(self.b, token, 0))
        try:
            await asyncio.wait_for(self.upstream_b.entered.wait(), 5)
            self.upstream_a.resume.set()
            self.problem(await task_a, 409, "session_changed")
        finally:
            self.upstream_a.resume.set()
            self.upstream_b.resume.set()
            await asyncio.gather(task_a, task_b)
        self.assertEqual(task_b.result().json()["version"], 1)
