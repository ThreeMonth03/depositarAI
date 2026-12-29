"""Check recovery of replies and the limits of the snapshot store."""

import asyncio
from unittest import mock

from depositarai.api.conversation.wire.public_replies import (
    MAX_OVERVIEW_DATASETS,
    OverviewRequest,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.catalog.formats import MAX_EXTENSION_CHARS
from depositarai.conditions.predicates import FORMATS
from depositarai.website_backend import redis_scripts
from depositarai.website_backend.session_limits import (
    SESSION_CAPACITY,
    SNAPSHOT_CAPACITY,
)
from depositarai.website_backend.sessions import Session
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
    _full_results,
    lose_reply,
)


class SharedSessionsTests(SharedSessionsFixture):
    async def test_update_timeout_recovers_the_same_turn_across_servers(self):
        redis = self.store_a.redis
        for after in (False, True):
            with self.subTest(after=after):
                token = await self.start(self.a)
                calls = len(self.upstream_a.calls)
                command = lose_reply(
                    redis.execute_command, redis_scripts.UPDATE, after=after
                )
                with mock.patch.object(redis, "execute_command", command):
                    response = await self.turn(
                        self.a, token, 0, attempt="a" * 32, protected=True
                    )
                recovered = await self.reconcile(token)
                self.assertEqual(200, recovered.status_code, recovered.text)
                self.assertEqual(1, recovered.json()["version"])
                self.assertIn("result", recovered.json())
                self.assertEqual(200, response.status_code, response.text)
                self.assertEqual(response.json(), recovered.json())
                self.assertEqual(calls + 1, len(self.upstream_a.calls))
                self.assertEqual([], self.upstream_b.calls)

    async def test_reconcile_reads_the_matching_commit_from_another_server(
        self,
    ):
        token = await self.start(self.a)
        attempt = "0:" + "a" * 32
        headers = {**self.bearer(token), "X-Search-Turn": attempt}
        absent = await self.b.get("/api/session", headers=headers)
        self.assertEqual(absent.status_code, 204, absent.text)

        committed = await self.a.post(
            "/api/turn",
            json={"query": "河川水質", "version": 0},
            headers=headers,
        )
        self.assertEqual(committed.status_code, 200, committed.text)
        version = committed.json()["result"]["search"]["data_version"]
        self.assertRegex(version, r"^data-[a-f0-9]{24}$")
        self.assertNotIn("X-BFF-Revision", committed.headers)
        state = await self.store_a.redis.get(self.store_a._key(token))
        self.assertNotIn(b'"result":', state)
        self.assertEqual(
            set(committed.json()),
            {
                "version",
                "result",
                "context_used",
                "trace",
                "interaction",
                "condition_editor",
                "condition_tools",
                "search_versions",
            },
        )
        recovered = await self.b.get("/api/session", headers=headers)
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json(), committed.json())
        feedback = await self.b.post(
            "/api/interactions",
            json={
                "version": 1,
                "action": "helpful",
                "proof": committed.json()["interaction"]["answer"],
            },
            headers=self.bearer(token),
        )
        self.assertEqual(204, feedback.status_code, feedback.text)
        self.assertNotIn("X-BFF-Revision", recovered.headers)
        self.assertEqual(self.upstream_b.calls, [])
        mismatch = await self.b.get(
            "/api/session",
            headers={**headers, "X-Search-Turn": "0:" + "b" * 32},
        )
        self.problem(mismatch, 409, "session_changed")

    async def test_distress_is_read_once_across_workers_without_a_commit(self):
        self.upstream_a.status, self.upstream_a.reason = "rejected", "distress"
        self.upstream_a.log_without_question = True
        for protected in (False, True):
            token = await self.start(self.a)
            key = self.store_a._key(token)
            before = await self.store_a.redis.get(key)
            reply = await self.turn(
                self.a, token, 0, attempt="a" * 32, protected=protected
            )
            self.assertEqual(200, reply.status_code)
            self.assertEqual(before, await self.store_b.redis.get(key))
            self.assertEqual(
                204,
                (await self.reconcile(token, attempt="b" * 32)).status_code,
            )
            reads = await asyncio.gather(
                self.reconcile(token), self.reconcile(token)
            )
            self.assertEqual([200, 204], sorted(r.status_code for r in reads))
            saved = next(r for r in reads if r.status_code == 200)
            self.assertEqual(reply.json(), saved.json())
            self.assertNotIn("interaction", saved.json())

    async def test_full_site_keeps_state_after_snapshot_budget_fills(self):
        from depositarai.website_backend.redis_sessions import SNAPSHOT_QUEUE

        self.upstream_a.results = _full_results()
        self.assertGreaterEqual(SESSION_CAPACITY, 1000)
        first = await self.start(self.a)
        reply = await self.turn(self.a, first, 0, attempt="a" * 32)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(len(reply.json()["result"]["search"]["cards"]), 20)
        self.assertGreaterEqual(len(reply.content), 125_000)
        self.assertLessEqual(len(reply.content), 133_000)
        for _ in range(SESSION_CAPACITY - 1):
            last = await self.start(self.a)
            reply = await self.turn(self.a, last, 0, attempt="a" * 32)
            self.assertEqual(reply.status_code, 200)

        redis = self.store_a.redis
        self.assertEqual(await redis.llen(SNAPSHOT_QUEUE), SNAPSHOT_CAPACITY)
        self.assert_committed_without_reply(await self.reconcile(first))
        saved = await self.reconcile(last)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json(), reply.json())
        refused = await self.b.post("/api/session", json={})
        self.problem(refused, 429, "session_capacity")

        followup = await self.turn(
            self.b, first, 1, "只要 CSV", attempt="b" * 32
        )
        self.assertEqual(followup.status_code, 200, followup.text)
        self.assertEqual(followup.json()["version"], 2)
        state = followup.json()["result"]["state"]
        self.assertEqual(state["topic"], "河川水質")
        self.assertEqual(state["formats"]["include"], ["CSV"])
        self.assertEqual(await redis.llen(SNAPSHOT_QUEUE), SNAPSHOT_CAPACITY)

    async def test_snapshot_expires_before_session_and_preserves_commit(self):
        token = await self.start(self.a)
        with mock.patch(
            "depositarai.website_backend.redis_sessions.SNAPSHOT_TTL_SECONDS",
            1,
        ):
            reply = await self.turn(self.a, token, 0, attempt="a" * 32)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual((await self.reconcile(token)).json(), reply.json())
        await asyncio.sleep(1.05)
        self.assert_committed_without_reply(await self.reconcile(token))
        self.problem(
            await self.reconcile(token, attempt="b" * 32),
            409,
            "session_changed",
        )
        self.assertEqual((await self.turn(self.b, token, 1)).status_code, 200)

    async def test_oversized_snapshot_preserves_commit(self):
        token = await self.start(self.a)
        with mock.patch(
            "depositarai.website_backend.redis_sessions.MAX_SNAPSHOT_BYTES", 1
        ):
            reply = await self.turn(self.a, token, 0, attempt="a" * 32)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assert_committed_without_reply(await self.reconcile(token))

    async def test_redis_snapshot_write_failure_preserves_commit(self):
        from redis.exceptions import ResponseError

        from depositarai.website_backend.redis_scripts import SAVE_SNAPSHOT

        token = await self.start(self.a)
        redis = self.store_a.redis
        execute = redis.execute_command

        async def fail_snapshot(*command):
            if command[:2] == ("EVAL", SAVE_SNAPSHOT):
                raise ResponseError("snapshot write refused")
            return await execute(*command)

        with mock.patch.object(redis, "execute_command", fail_snapshot):
            reply = await self.turn(self.a, token, 0, attempt="a" * 32)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assert_committed_without_reply(await self.reconcile(token))
        self.assertEqual((await self.turn(self.b, token, 1)).status_code, 200)

    async def test_maximum_width_fields_fit_the_state_budget(self):
        token = await self.start(self.a)
        key, redis = self.store_a._key(token), self.store_a.redis
        # Multibyte text, both condition groups and all overview IDs.
        word = "𠮷"
        extensions = [
            ".".join([chr(97 + index) * 16] * 3) for index in range(8)
        ]
        self.assertEqual(len(extensions[0]), MAX_EXTENSION_CHARS)
        session = Session(
            expires=0,
            owner="a" * 64,
            network="b" * 64,
            state=SearchState.model_validate(
                {
                    "topic": word * 256,
                    "publisher": {
                        "include": [word * 430],
                        "exclude": [word * 429 + "別"],
                    },
                    "unapplied_time": {
                        "calendar": "lunar",
                        "text": word * 128,
                    },
                    "formats": {
                        "mode": "all",
                        "include": list(FORMATS[:4]),
                        "exclude": list(FORMATS[-4:]),
                    },
                    "extensions": {
                        "mode": "all",
                        "include": extensions[:4],
                        "exclude": extensions[4:],
                    },
                }
            ),
            version=20,
            overview_version=20,
            overview=OverviewRequest(
                query=word * 512,
                submitted_query=word * 511 + "別",
                catalog_manifest_sha256="c" * 64,
                dataset_ids=[
                    f"00000000-0000-4000-8000-{index:012x}"
                    for index in range(MAX_OVERVIEW_DATASETS)
                ],
                confirmed_sources=[1, 2, 3, 4, 5],
            ),
            last_attempt="a" * 32,
            snapshot_id="b" * 32,
            retrieval_text=RetrievalText(
                query=word * 512,
                query_zh=word * 256,
                query_en=["a" * 128, "b" * 128, "c" * 128],
            ),
            previous_dataset_ids=tuple(
                f"00000000-0000-4000-8000-{index:012x}" for index in range(20)
            ),
            # No record question: asking one clears the longer overview.
            message=word * 512,
        )
        claim = "b" * 32
        await redis.set(key + ":turn", claim, ex=60)
        raw = await redis.get(key)
        self.assertEqual(
            1, await self.store_a._update(key, raw, session, claim)
        )
