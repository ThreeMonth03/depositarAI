"""Check how searches, edits and feedback cross website servers."""

import asyncio
import json

from depositarai.api.retrieval.schemas import RetrievalText
from tests.support.web_support import plain_search
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)


class SharedSessionsTests(SharedSessionsFixture):
    async def test_condition_id_survives_switch_using_the_committed_version(
        self,
    ):
        token = await self.start(self.a)
        first = await self.turn(self.a, token, 0, attempt="a" * 32)
        self.assertEqual(200, first.status_code, first.text)
        tools = first.json()["condition_editor"]
        reconciled = await self.reconcile(token)
        self.assertEqual(tools, reconciled.json()["condition_editor"])
        edit = {"op": "remove", "id": tools["ids"]["time"]}
        second = await self.b.post(
            "/api/turn",
            json={"version": 1, "edit": edit},
            headers=self.bearer(token),
        )
        self.assertEqual(200, second.status_code, second.text)
        self.assertEqual(
            {"op": "remove", "group": "time"},
            self.upstream_b.calls[-1]["edit"],
        )
        self.assertIsNone(second.json()["result"]["state"]["time"])
        stale = await self.a.post(
            "/api/turn",
            json={"version": 2, "edit": edit},
            headers=self.bearer(token),
        )
        self.problem(stale, 422, "invalid_condition_id")

    async def test_only_load_more_sends_the_first_search_across_servers(self):
        message = "河川水質 不要 PDF"
        years = {"group": "time", "start_year": 2021, "end_year": 2024}
        files = {"group": "formats_include", "mode": "any", "values": ["CSV"]}
        for edit, needs_id, sent in (
            ({"op": "repeat"}, False, message),
            ({"op": "update", "value": years}, True, None),
            ({"op": "remove"}, True, None),
            ({"op": "add", "value": files}, False, None),
        ):
            with self.subTest(op=edit["op"]):
                token = await self.start(self.a)
                first = await self.turn(self.a, token, 0, message)
                self.assertEqual(200, first.status_code, first.text)
                if needs_id:
                    ids = first.json()["condition_editor"]["ids"]
                    edit["id"] = ids["time"]
                reply = await self.edit(self.b, token, edit, "b" * 32)
                self.assertEqual(200, reply.status_code, reply.text)
                outgoing = self.upstream_b.calls[-1]
                self.assertEqual(edit["op"], outgoing["edit"]["op"])
                self.assertEqual(sent, outgoing.get("previous_message"))
                shown = [
                    card.dataset_id for card in self.upstream_a.results.cards
                ]
                self.assertEqual(
                    shown if sent else None,
                    outgoing.get("previous_dataset_ids"),
                )

    async def test_edit_reuses_text_across_servers_without_a_snapshot(
        self,
    ):
        token = await self.start(self.a)
        text = RetrievalText(
            query="河川水質", query_en=["river water quality"]
        )
        self.upstream_a.retrieval_text = text
        first = await self.turn(self.a, token, 0)
        self.assertEqual(200, first.status_code, first.text)
        self.assertNotIn("retrieval_text", first.json()["result"])
        key = self.store_a._key(token)
        redis = self.store_a.redis
        record = json.loads(await redis.get(key))
        self.assertIsNone(record["snapshot_id"])
        remove = {
            "op": "remove",
            "id": first.json()["condition_editor"]["ids"]["time"],
        }
        reply = await self.edit(self.b, token, remove, "b" * 32)
        self.assertEqual(200, reply.status_code, reply.text)
        self.assertEqual(
            text.model_dump(), self.upstream_b.calls[-1]["retrieval_text"]
        )
        self.assertIsNone(reply.json()["result"]["state"]["time"])
        cleared = await self.b.delete(
            "/api/session", headers=self.bearer(token)
        )
        self.assertEqual(200, cleared.status_code, cleared.text)
        self.assertIsNone(await redis.get(key))

    async def test_switch_rollback_and_replacing_the_old_server(self):
        token = await self.start(self.a)
        first = await self.turn(self.a, token, 0)
        self.assertEqual(first.status_code, 200, first.text)
        second = await self.turn(self.b, token, 1, "只要 CSV")
        self.assertEqual(second.status_code, 200, second.text)
        state = second.json()["result"]["state"]
        self.assertEqual(state["topic"], "河川水質")
        self.assertEqual(state["time"], {"start": "2020", "end": "2025"})
        self.assertEqual(state["formats"]["include"], ["CSV"])

        self.upstream_a.status = "clarification_required"
        self.upstream_a.reason = "missing_topic"
        clarify = await self.turn(self.a, token, 2, "附近")
        self.assertEqual(clarify.status_code, 200, clarify.text)
        self.assertEqual(self.upstream_a.calls[-1]["state"], state)
        self.assertEqual(
            clarify.json()["result"]["state"]["formats"]["include"], ["CSV"]
        )
        self.assertEqual(clarify.json()["version"], 3)

        await self.a.aclose()
        await self.store_a.close()
        await self.b.aclose()
        await self.store_b.close()
        replacement, upstream, _ = self.website("replacement")
        reply = await self.turn(replacement, token, 3, "改查全台")
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["version"], 4)
        self.assertEqual(upstream.calls[-1]["state"], state)
        self.assertEqual(upstream.clients[-1], self.upstream_a.clients[-1])

    async def test_previous_results_cross_servers_without_a_reply_snapshot(
        self,
    ):
        token = await self.start(self.a)
        text = RetrievalText(
            query="河川水質", query_en=["river water quality"]
        )
        self.upstream_a.retrieval_text = self.upstream_b.retrieval_text = text
        self.assertEqual(200, (await self.turn(self.a, token, 0)).status_code)
        self.upstream_b.results = plain_search()
        second = await self.turn(self.b, token, 1)
        self.assertEqual(200, second.status_code, second.text)
        self.assertEqual(
            text.model_dump(), self.upstream_b.calls[-1]["previous_search"]
        )
        self.assertEqual([], second.json()["result"]["search"]["cards"])
        self.assertEqual(200, (await self.turn(self.a, token, 2)).status_code)
        self.assertEqual(
            text.model_dump(), self.upstream_a.calls[-1]["previous_search"]
        )

    async def test_feedback_is_replaced_across_servers(self):
        token = await self.start(self.a)
        first = (await self.turn(self.a, token, 0)).raise_for_status().json()
        key = self.store_a._key(token) + ":feedback"

        async def vote(client, action):
            response = await client.post(
                "/api/interactions",
                json={
                    "version": first["version"],
                    "action": action,
                    "proof": first["interaction"]["answer"],
                },
                headers=self.bearer(token),
            )
            self.assertEqual(response.status_code, 204, response.text)

        await asyncio.gather(vote(self.a, "helpful"), vote(self.b, "helpful"))
        self.assertEqual(
            json.loads(await self.store_a.redis.get(key)), {"1:0": "helpful"}
        )
        await vote(self.b, "not_helpful")
        await vote(self.a, "not_helpful")
        self.assertEqual(
            json.loads(await self.store_b.redis.get(key)),
            {"1:0": "not_helpful"},
        )
        await self.store_a.clear(token, None, bool)
        self.assertIsNone(await self.store_b.redis.get(key))
