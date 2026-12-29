"""Check that a search and its attempt history survive a Redis restart."""

import json
import os
from pathlib import Path

from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.website_backend.upstream import UpstreamError

from .fixtures import SharedSessionsFixture


# web-sessions.sh restarts Redis between the next two classes.
def restart_checkpoint():
    return Path(os.environ["DEPOSITAR_TEST_SESSION_RESTART_FILE"])


class RestartCheckpointWriteTests(SharedSessionsFixture):
    async def test_write_restart_checkpoint(self):
        self.upstream_a.retrieval_text = RetrievalText(
            query="河川水質", query_en=["river water quality"]
        )
        retired, _ = await self.store_a.open(None)
        self.assertTrue(await self.store_a.clear(retired, None, bool))
        token, session = await self.store_a.open(None)
        scope = self.store_a.score_session(session)
        response = await self.a.post(
            "/api/turn",
            json={"query": "河川水質 CSV", "version": 0},
            headers={**self.bearer(token), "X-Search-Turn": "0:" + "a" * 32},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.upstream_a.error = UpstreamError(503)
        failed = await self.turn(
            self.a, token, 1, attempt="c" * 32, protected=True
        )
        self.problem(failed, 503, "upstream_unavailable")
        restart_checkpoint().write_text(
            json.dumps({"token": token, "key": scope.key})
        )


class RestartCheckpointReadTests(SharedSessionsFixture):
    async def test_read_restart_checkpoint(self):
        data = json.loads(restart_checkpoint().read_text())
        token = data["token"]
        async with self.store_b.turn(token, 1, None) as session:
            scope = self.store_b.score_session(session)
            self.assertGreater(session.cache_generation, 0)
        self.assertEqual(data["key"], scope.key)
        fresh, new_session = await self.store_b.open(None)
        self.addAsyncCleanup(self.store_b.clear, fresh, None, bool)
        self.addAsyncCleanup(self.store_b.clear, token, None, bool)
        self.assertEqual(
            session.cache_generation, new_session.cache_generation
        )
        response = await self.b.get(
            "/api/session",
            headers={**self.bearer(token), "X-Search-Turn": "0:" + "a" * 32},
        )
        self.assertEqual(response.status_code, 200, response.text)
        version = response.json()["result"]["search"]["data_version"]
        self.assertRegex(version, r"^data-[a-f0-9]{24}$")
        self.assertNotIn("X-BFF-Revision", response.headers)
        self.assertEqual(response.json()["version"], 1)
        state = response.json()["result"]["state"]
        self.assertEqual(state["topic"], "河川水質")
        self.assertEqual(state["formats"]["include"], ["CSV"])
        failed = await self.reconcile(token, version=1, attempt="c" * 32)
        self.assertEqual(failed.json()["status"], "failed")
        self.problem(
            await self.turn(
                self.b, token, 1, attempt="c" * 32, protected=True
            ),
            409,
            "attempt_failed",
        )
        tools = response.json()["condition_editor"]
        edit = {"op": "remove", "id": tools["ids"]["time"]}
        updated = await self.edit(self.b, token, edit, "b" * 32)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(
            ["river water quality"],
            self.upstream_b.calls[-1]["retrieval_text"]["query_en"],
        )
