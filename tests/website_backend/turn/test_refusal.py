"""Check refusals, distress replies and the option to search anyway."""

import asyncio
import copy
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import Busy, FairQueue
from depositarai.api.shared.config import Settings
from tests.support.dataset_fixtures import (
    PLAN,
    REFUSAL_CALLS,
    ConversationFixture,
    formats,
)

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_search_anyway_reuses_only_the_refused_query(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        backend.plan = {
            **PLAN,
            "topic": "潮位觀測",
            "roles": {"CSV": "include"},
        }
        query = "找潮位觀測,只要 CSV"
        first = self.turn(query=query)
        self.assertEqual(200, first.status_code, first.text)
        refusal = first.json()["result"]
        self.assertEqual("rejected", refusal["status"])
        self.assertEqual(MESSAGES["off_topic"], refusal["message"]["text"])
        token = refusal["search_anyway"]

        for other in ("河川水位", "水" * 513):
            with self.subTest(other=other[:10]):
                refused = self.turn(
                    query=other, version=1, search_anyway=token
                )
                self.assertEqual(422, refused.status_code, refused.text)
        self.assertEqual(REFUSAL_CALLS, [op for op, _, _ in backend.calls])

        forced = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(200, forced.status_code, forced.text)
        result = forced.json()["result"]
        self.assertEqual("ok", result["status"])
        self.assertTrue(result["search"]["cards"])
        self.assertEqual(formats(["CSV"]), result["state"]["formats"])
        self.assertEqual(
            [query, query],
            [data["query"] for op, data, _ in backend.calls if op == "scope"],
        )
        self.assertNotIn(
            "scope_override",
            next(
                data
                for op, data, _ in backend.calls
                if op == "conversation_plan"
            ),
        )
        self.assertNotIn("search_anyway", result)

    def test_a_question_about_the_site_keeps_its_answer_and_can_be_searched(
        self,
    ):
        backend = self.use_conversation_engine()
        backend.opinion = {"asks_for": "this_site"}
        backend.site_section = {"about": "cost_or_licence"}
        backend.plan = {**PLAN, "topic": "付費"}
        query = "這裡要付費嗎"
        self.headers["X-Search-Turn"] = "0:" + "c" * 32
        reply = self.turn(query=query).json()
        self.assertEqual("help#terms", reply["result"]["about_site"])
        # A page that lacks the field shows this.
        self.assertEqual("off_topic", reply["result"]["message"]["code"])
        lost = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(reply, lost.json())
        del self.headers["X-Search-Turn"]
        forced = self.turn(
            query=query,
            version=1,
            search_anyway=reply["result"]["search_anyway"],
        ).json()
        self.assertEqual("ok", forced["result"]["status"])
        self.assertNotIn("about_site", forced["result"])
        # The follow-up belongs to the search, although the answer model
        # takes it for a question about the site.
        after = self.turn(query="只要付費的", version=2).json()
        self.assertEqual("ok", after["result"]["status"])

    def test_an_unsafe_question_about_the_site_offers_no_search(self):
        """Something else can stand behind a harmless question."""
        for decision, offered in (
            ("search", True),
            ("out_of_scope", True),
            ("unsafe", False),
        ):
            with self.subTest(decision=decision):
                self.setUp()
                backend = self.use_conversation_engine()
                backend.scope = {"decision": decision}
                backend.opinion = {"asks_for": "this_site"}
                backend.site_section = {"about": "cost_or_licence"}
                result = self.turn(query="這裡要付費嗎").json()["result"]
                self.assertEqual("help#terms", result["about_site"])
                self.assertEqual(offered, "search_anyway" in result)

    def test_search_anyway_keeps_the_first_decision_about_storing(self):
        for asks_for, decision in (
            ("distress", "search"),
            ("maybe", "out_of_scope"),
            ("nothing", "out_of_scope"),
        ):
            with self.subTest(asks_for=asks_for):
                self.setUp()
                backend = self.use_conversation_engine()
                backend.scope = {"decision": decision}
                backend.opinion = {"asks_for": asks_for}
                backend.plan = {**PLAN, "topic": "潮位觀測"}
                first = self.turn(query="潮位觀測").json()
                backend.scope = {"decision": "unsafe"}
                backend.opinion = {"asks_for": "data"}
                forced = self.turn(
                    query="潮位觀測",
                    version=first["version"],
                    search_anyway=first["result"]["search_anyway"],
                )
                self.assertEqual("ok", forced.json()["result"]["status"])
                # The API then stores the words only if this is true.
                self.assertEqual(
                    asks_for == "nothing",
                    self.upstream.calls[-1].get("judged", False),
                )

    def test_a_search_goes_on_after_a_message_of_distress(self):
        backend = self.use_conversation_engine()
        backend.plan = {**PLAN, "topic": "潮位"}
        self.assertEqual(1, self.turn(query="潮位").json()["version"])
        session = self.store.get(self.token)
        session.record_question = "這份檔案有多大？"
        session.overview, session.overview_version = "summary", 1
        before = copy.deepcopy(vars(session))
        self.assertTrue(before["has_previous_results"])
        backend.opinion = {"asks_for": "distress"}
        self.headers["X-Search-Turn"] = "1:" + "c" * 32
        reply = self.turn(query="測試訊息", version=1).json()
        self.assertEqual("distress", reply["result"]["message"]["code"])
        self.assertEqual(1, reply["version"])
        self.assertNotIn("search_anyway", reply["result"])
        self.assertNotIn("interaction", reply)
        after = vars(self.store.get(self.token))
        moving = {
            "expires",
            "last_seen",
            "busy",
            "upstream_busy",
            "help_reply",
            "help_expires",
        }
        self.assertEqual(
            {k: v for k, v in before.items() if k not in moving},
            {k: v for k, v in after.items() if k not in moving},
        )
        lost = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(reply, lost.json())
        # A second read says that nobody knows, and not that it never arrived.
        again = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(204, again.status_code)
        self.assertNotIn("X-Search-Turn-Status", again.headers)

    def test_search_anyway_rejects_a_stale_refusal(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        normal = self.turn(query=query, version=1)
        self.assertEqual(200, normal.status_code, normal.text)
        self.assertEqual("rejected", normal.json()["result"]["status"])
        self.assertNotEqual(token, normal.json()["result"]["search_anyway"])
        for version, status in ((1, 409), (2, 422)):
            reply = self.turn(
                query=query, version=version, search_anyway=token
            )
            self.assertEqual(status, reply.status_code, reply.text)
        self.assertEqual(REFUSAL_CALLS * 2, [op for op, _, _ in backend.calls])

    def test_search_anyway_stays_until_the_first_search(self):
        backend = self.use_conversation_engine()
        backend.plan = {**PLAN, "topic": "潮位觀測"}
        backend.scope = {"decision": "out_of_scope"}
        self.turn(query="潮位")
        query = "潮位觀測"
        refusal = self.turn(query=query, version=1).json()["result"]
        forced = self.turn(
            query=query, version=2, search_anyway=refusal["search_anyway"]
        )
        self.assertEqual("ok", forced.json()["result"]["status"])
        later = self.turn(query="謝謝", version=3).json()["result"]
        self.assertEqual("off_topic", later["message"]["code"])
        self.assertNotIn("search_anyway", later)

    def test_search_anyway_cannot_retry_an_unsafe_refusal(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        self.headers.pop("Authorization")
        other = self.client.post("/api/session", json={}, headers=self.headers)
        self.headers["Authorization"] = "Bearer " + other.json()["token"]
        backend.scope = {"decision": "unsafe"}
        unsafe = self.turn(query=query)
        self.assertEqual(200, unsafe.status_code, unsafe.text)
        self.assertEqual(
            MESSAGES["unsafe"], unsafe.json()["result"]["message"]["text"]
        )
        self.assertNotIn("search_anyway", unsafe.json()["result"])
        reply = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(422, reply.status_code, reply.text)
        self.assertEqual(REFUSAL_CALLS * 2, [op for op, _, _ in backend.calls])

    def test_a_forbidden_message_has_no_search_anyway(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        backend.opinion = {"asks_for": "forbidden"}
        result = self.turn(query="鄰居的薪水").json()["result"]
        self.assertEqual("unsafe", result["message"]["code"])
        self.assertNotIn("search_anyway", result)

    def test_search_anyway_checks_unsafe_again_before_retrieval(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        backend.scope = {"decision": "unsafe"}
        forced = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(200, forced.status_code, forced.text)
        result = forced.json()["result"]
        self.assertEqual("rejected", result["status"])
        self.assertEqual(MESSAGES["unsafe"], result["message"]["text"])
        self.assertEqual("unsafe", result["message"]["code"])
        self.assertNotIn("search_anyway", result)
        self.assertEqual(REFUSAL_CALLS * 2, [op for op, _, _ in backend.calls])

    def test_a_second_opinion_shows_results_instead_of_a_refusal(self):
        """An unsafe refusal has no button, so only this lets it search."""
        backend = self.use_conversation_engine()
        backend.opinion = {"asks_for": "data"}
        backend.plan = {**PLAN, "topic": "酒駕取締件數"}
        for version, decision in enumerate(("out_of_scope", "unsafe")):
            with self.subTest(decision=decision):
                backend.scope = {"decision": decision}
                reply = self.turn(query="酒駕取締件數", version=version)
                self.assertEqual(200, reply.status_code, reply.text)
                result = reply.json()["result"]
                self.assertEqual("ok", result["status"])
                self.assertTrue(result["search"]["cards"])
                self.assertEqual("酒駕取締件數", result["state"]["topic"])
                self.assertNotIn("search_anyway", result)

    def test_search_anyway_preserves_planner_unsafe(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        query = "初任薪資"
        token = self.turn(query=query).json()["result"]["search_anyway"]
        backend.plan = {"kind": "unsafe", "topic": query}
        forced = self.turn(query=query, version=1, search_anyway=token)
        self.assertEqual(200, forced.status_code, forced.text)
        self.assertEqual(
            MESSAGES["unsafe"], forced.json()["result"]["message"]["text"]
        )
        calls = [op for op, _, _ in backend.calls]
        self.assertEqual([*REFUSAL_CALLS, "scope", "conversation_plan"], calls)

    def test_search_anyway_waits_for_a_scope_slot(self):
        settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused")
        )
        engine = ConversationEngine(settings, ConversationFixture())
        with (
            patch.object(FairQueue, "claim", side_effect=Busy("full")),
            patch.object(engine.search, "plain_search") as plain,
        ):
            with self.assertRaises(Busy):
                asyncio.run(
                    engine.turn(
                        TurnRequest(query="初任薪資", scope_override=True),
                        "scope-slot-test",
                    )
                )
        plain.assert_not_called()
